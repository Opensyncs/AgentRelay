from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.projects import ProjectRepository
from agentrelay.storage import connect
from agentrelay.workspace import discover, initialize


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = initialize(Path(self.temp.name))
        self.projects = ProjectRepository(self.workspace)

    def test_create_retrieve_list_and_update_after_reopen(self):
        self.assertEqual(self.projects.list(), [])
        first = self.projects.create("Zeta", "Original")
        second = self.projects.create("Alpha")
        reopened = ProjectRepository(discover(self.workspace.root))
        self.assertEqual(reopened.get(first.id), first)
        self.assertEqual(reopened.list(), [second, first])
        updated = reopened.update(first.id, name="Beta")
        self.assertEqual(updated.description, "Original")
        self.assertEqual(updated.created_at, first.created_at)
        self.assertEqual(reopened.update(first.id, description="").description, "")
        self.assertEqual(reopened.get(first.id).name, "Beta")

    def test_duplicates_and_conflicting_rename(self):
        first = self.projects.create("Example")
        second = self.projects.create("Other")
        with self.assertRaises(ConflictError):
            self.projects.create(" EXAMPLE ")
        with self.assertRaises(ConflictError):
            self.projects.update(second.id, name="example")
        self.assertEqual(self.projects.get(second.id), second)
        self.assertEqual(self.projects.update(first.id, name="EXAMPLE").name, "EXAMPLE")

    def test_invalid_inputs(self):
        for name in ("", "a" * 129, "bad\nname"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                self.projects.create(name)
        for description in ("\x00", "é" * (128 * 1024 + 1), "\ud800"):
            with self.subTest(description=repr(description[:10])), self.assertRaises(
                ValidationError
            ):
                self.projects.create("Valid", description)
        with self.assertRaises(ValidationError):
            self.projects.get("not-a-uuid")
        with self.assertRaises(ConflictError):
            self.projects.get(str(uuid4()))
        with self.assertRaises(ValidationError):
            self.projects.update(str(uuid4()))
        self.assertEqual(self.projects.list(), [])

    def test_untrusted_text_is_stored_literally(self):
        text = "'; DROP TABLE projects; --\n$(echo hello)\n\x1b[31m"
        project = self.projects.create("Unicode café", text)
        self.assertEqual(self.projects.get(project.id).description, text)
        self.assertEqual(len(self.projects.list()), 1)

    def test_failed_write_rolls_back_trigger_side_effects(self):
        project = self.projects.create("Original")
        with connect(self.workspace.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_update AFTER UPDATE ON projects
                BEGIN
                    UPDATE workspace SET name = 'Unexpected';
                    SELECT RAISE(FAIL, 'simulated write error');
                END
            """)
        with self.assertRaisesRegex(StorageError, "simulated write error"):
            self.projects.update(project.id, name="Changed")
        self.assertEqual(self.projects.get(project.id), project)
        self.assertEqual(discover(self.workspace.root), self.workspace)

    def test_concurrent_duplicate_creation(self):
        def create():
            try:
                return self.projects.create("Concurrent")
            except ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: create(), range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(len(self.projects.list()), 1)
