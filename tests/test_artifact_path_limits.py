"""AR-UX-06 shared portable path limits and compatibility regressions."""

import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agentrelay.artifacts import MANIFEST, _selection, _validate_manifest, export_artifacts, verify_artifacts
from agentrelay.errors import ValidationError
import test_artifacts


NAME_255 = "文" * 85
NAME_256 = NAME_255 + "a"
PATH_1024 = "/".join(("a" * 255, "b" * 255, "c" * 255, "d" * 252, "x", "y"))
DEPTH_32 = "/".join(["d"] * 32 + ["file"])


class PortablePathLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.bundle = self.root / "bundle"

    def test_component_byte_limit_before_file_or_git_access(self):
        for path in (NAME_256, NAME_256 + "/file", "a" * 256, "é" * 128, "😀" * 64):
            for commit in (None, "HEAD"):
                with self.subTest(path=path, commit=commit), \
                        patch("agentrelay.artifacts._regular_path", side_effect=AssertionError("File access")) as read, \
                        patch("agentrelay.artifacts._GitSource", side_effect=AssertionError("Git access")) as git:
                    with self.assertRaisesRegex(ValidationError, "255 UTF-8 bytes"):
                        export_artifacts(self.source, [path], self.bundle, commit=commit)
                    read.assert_not_called()
                    git.assert_not_called()
                    self.assertFalse(self.bundle.exists())

    def test_path_and_depth_limits_before_file_or_git_access(self):
        self.assertEqual(len(PATH_1024.encode("utf-8")), 1024)
        for path, message in ((PATH_1024 + "z", "1024 UTF-8 bytes"),
                              ("/".join([NAME_255] * 4 + ["x"]), "1024 UTF-8 bytes"),
                              ("d/" + DEPTH_32, "32 director")):
            for commit in (None, "HEAD"):
                with self.subTest(message=message, commit=commit), \
                        patch("agentrelay.artifacts._regular_path", side_effect=AssertionError("File access")) as read, \
                        patch("agentrelay.artifacts._GitSource", side_effect=AssertionError("Git access")) as git:
                    with self.assertRaisesRegex(ValidationError, message):
                        export_artifacts(self.source, [path], self.bundle, commit=commit)
                    read.assert_not_called()
                    git.assert_not_called()
                    self.assertFalse(self.bundle.exists())

    def test_manifest_limits_checked_before_directory_walk(self):
        self.bundle.mkdir()
        for path, message in ((NAME_256, "255 UTF-8 bytes"), (NAME_256 + "/file", "255 UTF-8 bytes"),
                              (PATH_1024 + "z", "1024 UTF-8 bytes"),
                              ("d/" + DEPTH_32, "32 director")):
            with self.subTest(message=message):
                self.write_manifest(path)
                with patch.object(Path, "iterdir", side_effect=AssertionError("Must validate before walking")):
                    with self.assertRaisesRegex(ValidationError, message):
                        verify_artifacts(self.bundle)

    def write_manifest(self, path):
        manifest = {"schema_version": 1, "files": [
            {"path": path, "size": 0, "sha256": hashlib.sha256(b"").hexdigest()},
        ]}
        (self.bundle / MANIFEST).write_bytes(json.dumps(manifest).encode("utf-8"))

    def test_valid_multibyte_boundary_and_existing_manifest_round_trip(self):
        paths = [NAME_255, "é" * 127, NAME_255 + "/file"]  # separate name and directory cases
        for path in paths:
            with self.subTest(path=path), TemporaryDirectory(dir=self.root) as directory:
                root = Path(directory)
                source = root / "src"
                source.mkdir()
                target = source / path
                target.parent.mkdir(parents=True, exist_ok=True)
                data = b"\x00\xff\r\n"
                target.write_bytes(data)
                out = root / "out"
                manifest = export_artifacts(source, [path], out)
                self.assertEqual((out / path).read_bytes(), data)
                self.assertEqual(verify_artifacts(out), manifest)
                # Schema-1 manifest written by the preceding implementation.
                old = (json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode()
                self.assertEqual((out / MANIFEST).read_bytes(), old)
                self.assertEqual(verify_artifacts(out), manifest)

    def test_exact_relative_length_and_directory_depth_are_valid(self):
        paths = sorted([PATH_1024, DEPTH_32, NAME_255])
        selected, tree = _selection(paths)
        self.assertEqual(selected, paths)
        manifest = {"schema_version": 1, "files": [
            {"path": path, "size": 0, "sha256": hashlib.sha256(b"").hexdigest()} for path in paths
        ]}
        self.assertEqual(_validate_manifest(manifest), tree)

    def test_path_index_stores_components_once_and_rejects_excessive_input(self):
        prefix = "/".join(["d" * 30] * 31)
        paths = [prefix + "/a", prefix + "/b"]
        _, root = _selection(paths)
        # A shared prefix is represented by one chain of component nodes,
        # rather than a separate full string for every ancestor directory.
        node = root
        for _ in range(31):
            self.assertEqual(list(node.children), ["d" * 30])
            node = node.children["d" * 30]
        self.assertEqual(set(node.children), {"a", "b"})
        self.assertTrue(all(child.is_file and not child.children for child in node.children.values()))
        with self.assertRaisesRegex(ValidationError, "1024 UTF-8 bytes"):
            _selection(["d/" * 100_000 + "file"])
        with patch("agentrelay.artifacts.MAX_FILE", 130):
            with self.assertRaisesRegex(ValidationError, "manifest byte budget"):
                _selection(["a", "b", "c"])


@unittest.skipUnless(shutil.which("git"), "Optional Git executable unavailable")
class CommittedPathLimitTests(unittest.TestCase):
    git = test_artifacts.CommittedArtifactTests.git
    setUp = test_artifacts.CommittedArtifactTests.setUp

    def test_committed_multibyte_boundary(self):
        path = NAME_255
        data = b"\x00\xff\r\n"
        (self.repo / path).write_bytes(data)
        self.git("add", "--", path)
        self.git("commit", "-m", "Portable filename")
        manifest = export_artifacts(self.repo, [path], self.destination, commit="HEAD")
        self.assertEqual((self.destination / path).read_bytes(), data)
        self.assertEqual(verify_artifacts(self.destination), manifest)
