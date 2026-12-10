"""Diagnostic path matching must recognize identity without accepting shadow files."""

from importlib.metadata import PackagePath
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from agentrelay import __version__, diagnostics


class DoctorPathIdentityTests(unittest.TestCase):
    def test_same_file_with_different_spelling_and_distinct_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "module.py"
            alias = root / "alias.py"
            shadow = root / "shadow.py"
            original.write_bytes(b"fixture")
            os.link(original, alias)
            shadow.write_bytes(original.read_bytes())

            self.assertTrue(diagnostics._same_path(original, alias))
            self.assertFalse(diagnostics._same_path(original, shadow))
            self.assertFalse(diagnostics._same_path(original, root / "missing.py"))

    def test_lexical_match_and_inaccessible_distinct_path(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "missing.py"
            second = root / "other.py"
            # Retain the existing normalized spelling behavior, including
            # diagnostic paths that have not been created yet.
            self.assertTrue(diagnostics._same_path(first, root / "." / "missing.py"))
            self.assertFalse(diagnostics._same_path(None, first))
            with patch.object(os.path, "samefile", side_effect=PermissionError):
                self.assertFalse(diagnostics._same_path(first, second))

    def test_linked_interpreters_in_different_environments_remain_mismatched(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "environment-a" / "python"
            second = root / "environment-b" / "python"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_bytes(b"fixture interpreter")
            os.link(first, second)
            self.assertTrue(os.path.samefile(first, second))
            self.assertFalse(diagnostics._same_interpreter_path(first, second))
            self.assertTrue(diagnostics._same_interpreter_path(first, first))

    @unittest.skipUnless(os.name == "nt", "Windows short-name path fixture")
    def test_windows_short_name_metadata_and_path_match(self):
        import ctypes

        with TemporaryDirectory(prefix="agentrelay-long-diagnostic-path-") as directory:
            root = Path(directory).resolve()
            short_path = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
            short_path.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
            short_path.restype = ctypes.c_uint
            buffer = ctypes.create_unicode_buffer(32768)
            length = short_path(str(root), buffer, len(buffer))
            if not length or length >= len(buffer) or os.path.normcase(buffer.value) == os.path.normcase(str(root)):
                self.skipTest("Filesystem does not provide a distinct short-name alias")
            alias = Path(buffer.value)
            self.assertTrue(os.path.samefile(root, alias))

            package = root / "agentrelay"
            package.mkdir()
            module = package / "__init__.py"
            module.write_bytes(b"fixture package")
            diagnostic_file = package / "diagnostics.py"
            diagnostic_file.write_bytes(b"fixture diagnostics")
            scripts = root / "Scripts"
            scripts.mkdir()
            launcher = scripts / "agentrelay.exe"
            launcher.write_bytes(b"not executed")
            python = scripts / "python.exe"
            python.write_bytes(b"not executed")
            shadow = root / "other" / "__init__.py"
            shadow.parent.mkdir()
            shadow.write_bytes(module.read_bytes())

            distribution = Mock(version=__version__)
            distribution.files = [PackagePath("agentrelay/__init__.py"), PackagePath("agentrelay.exe")]
            locations = {"agentrelay/__init__.py": alias / "agentrelay/__init__.py",
                         "agentrelay.exe": alias / "Scripts/agentrelay.exe", "": alias}
            distribution.locate_file.side_effect = lambda file: locations[str(file)]
            with patch.object(diagnostics, "__file__", str(diagnostic_file)), \
                    patch.object(diagnostics.metadata, "distribution", return_value=distribution), \
                    patch.object(diagnostics.sysconfig, "get_path", return_value=str(scripts)), \
                    patch.object(diagnostics.sys, "executable", str(python)), \
                    patch.object(diagnostics.shutil, "which", side_effect=lambda name: (
                        str(launcher) if name == "agentrelay" else str(alias / "Scripts/python.exe")
                    )):
                result = diagnostics.diagnose()
                self.assertTrue(result["installation"]["module_registered"])
                self.assertEqual(result["console"]["status"], "matches_installation")
                self.assertFalse(result["python"]["path_mismatch"])

                locations["agentrelay/__init__.py"] = shadow
                result = diagnostics.diagnose()
                self.assertFalse(result["installation"]["module_registered"])
                self.assertEqual(result["console"]["status"], "unverified")
