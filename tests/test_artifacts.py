"""Milestone 2.5: portable file bundles, exact Git blobs and integrity checks."""

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from agentrelay.artifacts import MANIFEST, export_artifacts, verify_artifacts
from agentrelay.errors import ConflictError, StorageError, ValidationError
from test_cli_usability import run_cli


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "project files"
        self.source.mkdir()
        self.files = {
            "docs/café 文書.txt": "Line one\r\nLine two\r\n☕".encode(),
            "docs/LF.txt": b"line one\nline two\n",
            "images/raw.bin": bytes(range(256)) * 8193,
            "empty.txt": b"",
            "[literal].txt": b"literal selection",
        }
        for path, data in self.files.items():
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (self.source / "unselected.txt").write_bytes(b"not included")
        self.bundle = self.root / "review"

    def export(self):
        return export_artifacts(self.source, list(self.files), self.bundle)

    def test_export_exact_bytes_and_deterministic_manifest(self):
        manifest = self.export()
        expected = [{"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    for path, data in sorted(self.files.items())]
        self.assertEqual(manifest, {"schema_version": 1, "files": expected})
        self.assertEqual(verify_artifacts(self.bundle), manifest)
        self.assertEqual({p.relative_to(self.bundle).as_posix() for p in self.bundle.rglob("*") if p.is_file()},
                         set(self.files) | {MANIFEST})
        for path, data in self.files.items():
            self.assertEqual((self.bundle / path).read_bytes(), data)
            self.assertEqual((self.source / path).read_bytes(), data)
        second = self.root / "second"
        export_artifacts(self.source, list(reversed(self.files)), second)
        self.assertEqual((self.bundle / MANIFEST).read_bytes(), (second / MANIFEST).read_bytes())

    def test_cli_works_without_workspace_or_git(self):
        args = ["artifact", "export", "--root", str(self.source), "--file", "docs/café 文書.txt",
                "--file", "images/raw.bin", "--out", str(self.bundle)]
        result = run_cli(self.root, *args, path=self.root)
        actual = json.loads(result.stdout)
        self.assertEqual(actual, json.loads(run_cli(self.root, "artifact", "verify", str(self.bundle),
                                                   path=self.root).stdout))
        self.assertFalse((self.root / ".agentrelay").exists())
        run_cli(self.root, *args, code=3, path=self.root)
        (self.bundle / "images/raw.bin").write_bytes(b"changed")
        run_cli(self.root, "artifact", "verify", str(self.bundle), code=2, path=self.root)

    def test_verify_detects_missing_changed_and_extra_entries(self):
        self.export()
        target = self.bundle / "docs/LF.txt"
        original = target.read_bytes()
        for change in ("missing", "same-size", "appended", "extra-file", "extra-directory"):
            with self.subTest(change=change):
                extra = self.bundle / "extra"
                if change == "missing":
                    target.unlink()
                elif change == "same-size":
                    target.write_bytes(b"x" * len(original))
                elif change == "appended":
                    target.write_bytes(original + b"!")
                elif change == "extra-file":
                    extra.write_bytes(b"extra")
                else:
                    extra.mkdir()
                with self.assertRaises(ValidationError):
                    verify_artifacts(self.bundle)
                target.write_bytes(original)
                if extra.is_dir():
                    extra.rmdir()
                else:
                    extra.unlink(missing_ok=True)
        verify_artifacts(self.bundle)

    def test_selection_rejects_nonportable_ambiguous_and_reserved_paths(self):
        for selection in (
            [], [""], ["../outside"], ["/absolute"], ["C:/outside"], ["docs\\LF.txt"],
            ["docs//LF.txt"], ["docs/./LF.txt"], ["docs/../empty.txt"], ["NUL.txt"],
            ["docs/space "], ["docs/trailing."], ["docs/a:b"], ["*.txt"],
            ["manifest.json"], ["Manifest.JSON/anything"], [".git/config"], [".agentrelay/workspace.sqlite3"],
            ["empty.txt", "empty.txt"], ["docs/LF.txt", "DOCS/lf.txt"],
            ["docs/LF.txt", "docs/lf.txt"], ["docs", "docs/LF.txt"],
            ["café.txt", "cafe\u0301.txt"],
        ):
            with self.subTest(selection=selection):
                with self.assertRaises(ValidationError):
                    export_artifacts(self.source, selection, self.bundle)
                self.assertFalse(self.bundle.exists())

    def test_missing_and_directory_selection_publish_nothing(self):
        for name, error in (("missing.txt", FileNotFoundError), ("docs", ValidationError)):
            with self.subTest(name=name):
                with self.assertRaises(error):
                    export_artifacts(self.source, ["empty.txt", name], self.bundle)
                self.assertFalse(self.bundle.exists())

    def test_existing_destinations_are_never_modified(self):
        self.bundle.mkdir()
        existing = self.bundle / "keep"
        existing.write_bytes(b"existing data")
        with self.assertRaises(ConflictError):
            self.export()
        self.assertEqual(list(self.bundle.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"existing data")
        existing.unlink()
        self.bundle.rmdir()
        self.bundle.write_bytes(b"existing file")
        with self.assertRaises(ConflictError):
            self.export()
        self.assertEqual(self.bundle.read_bytes(), b"existing file")

    def test_competing_exports_cannot_replace_a_bundle(self):
        barrier = Barrier(2)

        def attempt():
            barrier.wait(timeout=10)
            try:
                self.export()
                return "created"
            except ConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertCountEqual(results, ["created", "conflict"])
        verify_artifacts(self.bundle)

    def test_interrupted_copy_cleans_up_and_allows_retry(self):
        def fail(source, output):
            output.write(source.read(10))
            raise KeyboardInterrupt
        with patch("agentrelay.artifacts._measure", side_effect=fail):
            with self.assertRaises(KeyboardInterrupt):
                self.export()
        self.assertFalse(self.bundle.exists())
        self.assertEqual(sorted(p.relative_to(self.source).as_posix()
                                for p in self.source.rglob("*") if p.is_file()),
                         sorted([*self.files, "unselected.txt"]))
        self.export()
        verify_artifacts(self.bundle)

    def test_malformed_manifest_is_rejected_before_accessing_listed_paths(self):
        self.export()
        manifest_path = self.bundle / MANIFEST
        original = manifest_path.read_bytes()
        for mutate in (
            lambda m: m.update(schema_version=True),
            lambda m: m.update(schema_version=2),
            lambda m: m.update(git_commit="HEAD"),
            lambda m: m["files"][0].update(size=True),
            lambda m: m["files"][0].update(size=-1),
            lambda m: m["files"][0].update(sha256="bad"),
            lambda m: m["files"][0].update(path="../outside"),
            lambda m: m["files"].append(m["files"][0]),
            lambda m: m["files"].reverse(),
            lambda m: m.update(files=[]),
        ):
            manifest = json.loads(original)
            mutate(manifest)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(ValidationError):
                verify_artifacts(self.bundle)
        for data in (b'{"schema_version":1,"schema_version":1,"files":[]}', b"\xff", b"{}"):
            manifest_path.write_bytes(data)
            with self.assertRaises(ValidationError):
                verify_artifacts(self.bundle)

    def test_links_are_not_followed(self):
        outside = self.root / "outside"
        outside.write_bytes(b"outside")
        link = self.source / "link"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Creating test symlinks is unavailable: {exc}")
        with self.assertRaises(ValidationError):
            export_artifacts(self.source, ["link"], self.bundle)
        self.assertFalse(self.bundle.exists())
        directory_link = self.source / "linked-dir"
        directory_link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValidationError):
            export_artifacts(self.source, ["linked-dir/outside"], self.bundle)
        self.export()
        target = self.bundle / "empty.txt"
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaises(ValidationError):
            verify_artifacts(self.bundle)
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_missing_git_is_only_an_error_for_committed_export(self):
        with patch("agentrelay.artifacts.shutil.which", return_value=None):
            with self.assertRaisesRegex(StorageError, "Git is required"):
                export_artifacts(self.source, ["empty.txt"], self.bundle, commit="HEAD")
            self.assertFalse(self.bundle.exists())
            self.export()
            verify_artifacts(self.bundle)


@unittest.skipUnless(shutil.which("git"), "Optional Git executable unavailable")
class CommittedArtifactTests(unittest.TestCase):
    def git(self, *args):
        result = run(["git", "--literal-pathspecs", "-C", str(self.repo), *args],
                     capture_output=True, check=True, timeout=30)
        return result.stdout

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repository"
        self.repo.mkdir()
        self.git("init", "--template=")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@localhost")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "true")
        (self.repo / ".gitattributes").write_bytes(b"*.txt text eol=crlf\n*.bin -text\n")
        self.paths = ["café.txt", "[literal].txt", "data.bin"]
        for path in self.paths:
            (self.repo / path).write_bytes(b"a\r\nb\r\n" if path.endswith(".txt") else b"\x00\xff\r\n")
        self.git("add", "--", ".gitattributes", *self.paths)
        self.git("commit", "-m", "Fixture")
        self.commit = self.git("rev-parse", "HEAD").decode().strip()
        for path in self.paths:
            (self.repo / path).write_bytes(b"dirty worktree")
        (self.repo / "untracked.txt").write_bytes(b"untracked")
        self.destination = self.root / "review"

    def test_exact_selected_blobs_and_provenance(self):
        head = self.git("rev-parse", "HEAD")
        before = self.git("status", "--porcelain")
        result = run_cli(self.root, "artifact", "export", "--root", str(self.repo),
                         "--commit", "HEAD", "--file", self.paths[0], "--file", self.paths[1],
                         "--file", self.paths[2], "--out", str(self.destination))
        manifest = json.loads(result.stdout)
        self.assertEqual(manifest["git_commit"], self.commit)
        self.assertEqual(verify_artifacts(self.destination), manifest)
        self.assertEqual({p.name for p in self.destination.iterdir()}, {*self.paths, MANIFEST})
        for path in self.paths:
            expected = self.git("cat-file", "blob", f"{self.commit}:{path}")
            self.assertEqual((self.destination / path).read_bytes(), expected)
            self.assertEqual((self.repo / path).read_bytes(), b"dirty worktree")
        self.assertEqual((self.destination / self.paths[0]).read_bytes(), b"a\nb\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("status", "--porcelain"), before)
        # Verification only depends on files and the manifest, even for commits.
        with patch("agentrelay.artifacts.shutil.which", return_value=None):
            self.assertEqual(verify_artifacts(self.destination), manifest)

    def test_untracked_missing_or_directory_paths_and_invalid_commit_fail(self):
        (self.repo / "nested").mkdir()
        (self.repo / "nested" / "file.txt").write_bytes(b"nested")
        self.git("add", "--", "nested/file.txt")
        self.git("commit", "-m", "Add nested file")
        for path, commit, error in (
            ("untracked.txt", "HEAD", ValidationError), ("missing.txt", "HEAD", ValidationError),
            ("nested", "HEAD", ValidationError), ("nested/file.txt", self.commit, ValidationError),
            ("café.txt", "missing-ref", StorageError), ("café.txt", "--help", StorageError),
        ):
            with self.subTest(path=path, commit=commit):
                with self.assertRaises(error):
                    export_artifacts(self.repo, [path], self.destination, commit=commit)
                self.assertFalse(self.destination.exists())

    def test_commit_selection_excludes_link_and_gitlink_entries(self):
        blob = self.git("rev-parse", "HEAD:data.bin").decode().strip()
        # Index metadata can represent symlinks without requiring OS privileges.
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},linked-file")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.commit},submodule")
        self.git("commit", "-m", "Nonregular Git entries")
        for path in ("linked-file", "submodule"):
            with self.subTest(path=path):
                with self.assertRaises(ValidationError):
                    export_artifacts(self.repo, [path], self.destination, commit="HEAD")
                self.assertFalse(self.destination.exists())
