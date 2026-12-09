"""AR-M23-01: an explicitly empty description is still an explicit option."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agentrelay import cli
from agentrelay.projects import ProjectRepository
from agentrelay.storage import MIGRATIONS, connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import initialize


class DescriptionArgumentTests(unittest.TestCase):
    def fixture(self, root, version):
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:version]), patch(
            "agentrelay.storage.SCHEMA_VERSION", version
        ):
            workspace = initialize(root)
        project = ProjectRepository(workspace).create("Reading list").id
        task = None
        if version >= 2:
            task = TaskRepository(workspace).create(project, TaskRevision(
                "Existing task", "Original description", [], ["Show empty list"], "normal", None,
            ))["task"]["id"]
        return workspace, project, task

    def assert_conflict(self, version, action, inline, file_first, stdin):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, project, task = self.fixture(root, version)
            source = root / "description.txt"
            source.write_bytes(b"File description\r\n")
            args = ["--workspace", str(root), "task", action]
            if action == "create":
                args.extend(["--project", project, "--title", "New task", "--criterion", "Show empty list"])
            else:
                args.append(task)
            alternative = ["--description-file", "-" if stdin else str(source)]
            args.extend(alternative + inline if file_first else inline + alternative)
            baseline = workspace.database.read_bytes()
            with connect(workspace.database) as connection:
                original = list(connection.iterdump())
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
            stdout, stderr = io.StringIO(), io.StringIO()
            with io.TextIOWrapper(io.BytesIO(b"Stdin description\r\n"), encoding="utf-8") as stream:
                with patch("sys.stdin", stream), redirect_stdout(stdout), redirect_stderr(stderr), \
                        patch.object(cli, "discover", wraps=cli.discover) as discovery, \
                        patch.object(cli, "read_text", wraps=cli.read_text) as read_text:
                    with self.assertRaises(SystemExit) as error:
                        cli.main(args)
                    self.assertEqual(error.exception.code, 2)
                    discovery.assert_not_called()
                    read_text.assert_not_called()
                    self.assertEqual(stream.buffer.tell(), 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("not allowed with argument", stderr.getvalue())
            self.assertIn("--description", stderr.getvalue())
            self.assertIn("--description-file", stderr.getvalue())
            with connect(workspace.database) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
                self.assertEqual(list(connection.iterdump()), original)
            self.assertTrue(workspace.database.read_bytes() == baseline)
            self.assertEqual(source.read_bytes(), b"File description\r\n")

    def test_empty_inline_create_conflicts_before_discovery_or_read(self):
        for version in (1, 2, 3):
            for file_first in (False, True):
                for stdin in (False, True):
                    for inline in (["--description", ""], ["--description="]):
                        with self.subTest(version=version, file_first=file_first,
                                          stdin=stdin, inline=inline):
                            self.assert_conflict(version, "create", inline, file_first, stdin)

    def test_empty_inline_update_conflicts_before_discovery_or_read(self):
        for version in (2, 3):
            for file_first in (False, True):
                for stdin in (False, True):
                    with self.subTest(version=version, file_first=file_first, stdin=stdin):
                        self.assert_conflict(version, "update", ["--description", ""], file_first, stdin)

    def test_valid_empty_description_create_and_update(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _, project, task = self.fixture(root, 3)
            empty = root / "empty.txt"
            empty.write_bytes(b"")
            populated = root / "populated.txt"
            populated.write_bytes(b"File description\r\n")

            def run(*args, data=b""):
                stdout, stderr = io.StringIO(), io.StringIO()
                with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as stream:
                    with patch("sys.stdin", stream), redirect_stdout(stdout), redirect_stderr(stderr):
                        self.assertEqual(cli.main(["--workspace", str(root), *args]), 0, stderr.getvalue())
                return json.loads(stdout.getvalue())

            create = ["task", "create", "--project", project, "--title", "New task",
                      "--criterion", "Show empty list"]
            for alternative in ([], ["--description", ""], ["--description="],
                                ["--description-file", str(empty)], ["--description-file", "-"]):
                with self.subTest(create=alternative):
                    self.assertEqual(run(*create, *alternative)["revision"]["description"], "")
            self.assertEqual(run(*create, "--description-file", str(populated))["revision"]["description"],
                             "File description\r\n")
            self.assertEqual(run(*create, "--description-file", "-", data=b"Stdin\r\n")
                             ["revision"]["description"], "Stdin\r\n")

            self.assertEqual(run("task", "update", task, "--title", "Renamed")["revision"]["description"],
                             "Original description")
            for alternative in (["--description", ""], ["--description="],
                                ["--description-file", str(empty)], ["--description-file", "-"]):
                with self.subTest(update=alternative):
                    run("task", "update", task, "--description", "Nonempty")
                    self.assertEqual(run("task", "update", task, *alternative)["revision"]["description"], "")
