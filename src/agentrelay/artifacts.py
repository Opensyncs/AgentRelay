"""Explicit, byte-preserving review bundles with a portable integrity manifest."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryFile
import unicodedata

from .errors import ConflictError, StorageError, ValidationError
from .interchange import MAX_FILE, read_json


MANIFEST = "manifest.json"
MAX_COMPONENT_BYTES = 255
MAX_PATH_BYTES = 1024
MAX_DIRECTORY_DEPTH = 32
_DEVICES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    prefix + digit for prefix in ("com", "lpt") for digit in "123456789¹²³"
}


def _portable_parts(path):
    if not isinstance(path, str):
        raise ValidationError("Artifact paths must be strings.")
    # Each Unicode code point occupies at least one UTF-8 byte. Bound the
    # encoding and splitting work even for an oversized input string.
    if len(path) > MAX_PATH_BYTES:
        raise ValidationError(f"Artifact relative paths may contain at most {MAX_PATH_BYTES} UTF-8 bytes.")
    try:
        size = len(path.encode("utf-8"))
    except UnicodeError as exc:
        raise ValidationError("Artifact paths must be valid UTF-8.") from exc
    if size > MAX_PATH_BYTES:
        raise ValidationError(f"Artifact relative paths may contain at most {MAX_PATH_BYTES} UTF-8 bytes.")
    if path.count("/") > MAX_DIRECTORY_DEPTH:
        raise ValidationError(f"Artifact paths may contain at most {MAX_DIRECTORY_DEPTH} directories.")
    parts = path.split("/")
    for part in parts:
        if len(part.encode("utf-8")) > MAX_COMPONENT_BYTES:
            raise ValidationError(f"Artifact filename components may contain at most {MAX_COMPONENT_BYTES} UTF-8 bytes.")
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or any(ord(char) < 32 or char in '<>:"\\|?*' for char in part)
                or part.casefold().split(".")[0].rstrip(" ") in _DEVICES
                or part.casefold() in (".git", ".agentrelay")):
            raise ValidationError(f"Invalid portable artifact path: {path!r}")
    if parts[0].casefold() == MANIFEST:
        raise ValidationError(f"The bundle reserves {MANIFEST}.")
    return parts, size


@dataclass(slots=True)
class _PathNode:
    name: str
    children: dict = field(default_factory=dict)
    is_file: bool = False


def _component_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def _selection(paths):
    """Reject duplicates, portable aliases and file/directory collisions."""
    root = _PathNode("")
    files = []
    minimum_manifest_bytes = 0
    for path in paths:
        parts, size = _portable_parts(path)
        # A manifest must contain at least the path bytes and its 64-digit
        # digest. Reject impossible selections before growing the index.
        minimum_manifest_bytes += size + 64
        if minimum_manifest_bytes > MAX_FILE:
            raise ValidationError("Artifact selection exceeds the manifest byte budget (2 MiB).")
        node = root
        for part in parts:
            if node.is_file:
                raise ValidationError(f"Artifact file/directory collision: {path!r}")
            key = _component_key(part)
            child = node.children.get(key)
            if child is None:
                child = node.children[key] = _PathNode(part)
            elif child.name != part:
                raise ValidationError(f"Portable path collision: {path!r}")
            node = child
        if node.is_file:
            raise ValidationError(f"Duplicate artifact path: {path!r}")
        if node.children:
            raise ValidationError(f"Artifact file/directory collision: {path!r}")
        node.is_file = True
        files.append(path)
    if not files:
        raise ValidationError("Select at least one file.")
    return sorted(files), root


def _mode(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValidationError(f"Links and reparse points are not artifact inputs: {path}")
    return info


def _directory(path):
    if not stat.S_ISDIR(_mode(path).st_mode):
        raise ValidationError(f"Expected a directory: {path}")
    return path.resolve()


def _regular_path(root, relative):
    path = root
    parts = relative.split("/")
    for part in parts[:-1]:
        path = path / part
        if not stat.S_ISDIR(_mode(path).st_mode):
            raise ValidationError(f"Expected a directory: {path}")
    path = path / parts[-1]
    if not stat.S_ISREG(_mode(path).st_mode):
        raise ValidationError(f"Expected a regular file: {path}")
    return path


@contextmanager
def _open_regular(path):
    before = _mode(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValidationError(f"Expected a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise StorageError(f"Artifact changed before reading: {path}")
        yield stream
        after = os.fstat(stream.fileno())
        if (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise StorageError(f"Artifact changed while reading: {path}")


def _measure(stream, destination=None):
    checksum = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        if destination is not None:
            destination.write(chunk)
        size += len(chunk)
        checksum.update(chunk)
    return {"size": size, "sha256": checksum.hexdigest()}


class _GitSource:
    """Read regular blobs at one resolved commit; never check out or filter files."""

    def __init__(self, root, revision, paths):
        executable = shutil.which("git")
        if not executable:
            raise StorageError("Git is required only for committed-file export.")
        self.command = [executable, "--no-pager", "--no-replace-objects",
                        "--literal-pathspecs", "-c", "protocol.allow=never", "-C", str(root)]
        self.env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        self.env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
                        GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
        if self._read("rev-parse", "--show-prefix").strip():
            raise ValidationError("Committed export requires the repository root.")
        self.commit = self._read("rev-parse", "--verify", "--end-of-options",
                                 revision + "^{commit}").decode("ascii").strip()
        self.blobs = {}
        for path in paths:
            entry = self._read("ls-tree", "-z", self.commit, "--", path)
            header, _, name = entry.partition(b"\t")
            fields = header.split()
            if (len(fields) != 3 or fields[0] not in (b"100644", b"100755")
                    or fields[1] != b"blob" or name != path.encode("utf-8") + b"\0"):
                raise ValidationError(f"Not an explicitly selected regular committed file: {path}")
            self.blobs[path] = fields[2].decode("ascii")

    def _read(self, *args):
        try:
            result = subprocess.run([*self.command, *args], env=self.env, capture_output=True,
                                    timeout=30, check=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise StorageError(f"Cannot read committed Git files ({args[0]}). Check the local repository and revision.") from exc
        return result.stdout

    @contextmanager
    def open(self, path):
        with TemporaryFile() as errors:
            with subprocess.Popen([*self.command, "cat-file", "blob", self.blobs[path]],
                                  env=self.env, stdout=subprocess.PIPE, stderr=errors) as process:
                try:
                    yield process.stdout
                    if process.wait() != 0:
                        raise StorageError(f"Cannot read committed blob: {path}")
                finally:
                    if process.poll() is None:
                        process.kill()


def _manifest_bytes(manifest):
    data = (json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_FILE:
        raise ValidationError("Artifact manifest exceeds 2 MiB.")
    return data


def export_artifacts(root: Path, paths, destination: Path, *, commit=None):
    """Copy exactly the selected files to a new directory, writing the manifest last."""
    root = _directory(root)
    paths, _ = _selection(paths)
    destination = _directory(destination.absolute().parent) / destination.name
    if os.path.lexists(destination):
        raise ConflictError(f"Artifact destination already exists: {destination}")

    git = _GitSource(root, commit, paths) if commit is not None else None
    sources = {} if git else {path: _regular_path(root, path) for path in paths}
    manifest = {"schema_version": 1, "files": []}
    if git:
        manifest["git_commit"] = git.commit

    # Reserve an entirely new directory, then create each file exclusively.
    # On ordinary errors remove only paths created by this export.
    with ExitStack() as cleanup:
        try:
            destination.mkdir()
        except FileExistsError as exc:
            raise ConflictError(f"Artifact destination already exists: {destination}") from exc
        cleanup.callback(destination.rmdir)
        directories = {destination}
        for path in paths:
            target = destination
            parts = path.split("/")
            for part in parts[:-1]:
                target = target / part
                if target not in directories:
                    target.mkdir()
                    cleanup.callback(target.rmdir)
                    directories.add(target)
            target = target / parts[-1]
            with git.open(path) if git else _open_regular(sources[path]) as source:
                with target.open("xb") as output:
                    cleanup.callback(target.unlink)
                    manifest["files"].append({"path": path, **_measure(source, output)})
        data = _manifest_bytes(manifest)
        target = destination / MANIFEST
        with target.open("xb") as output:
            cleanup.callback(target.unlink)
            output.write(data)
        cleanup.pop_all()
    return manifest


def _validate_manifest(manifest):
    if (not isinstance(manifest, dict)
            or manifest.keys() not in ({"schema_version", "files"}, {"schema_version", "files", "git_commit"})
            or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
            or not isinstance(manifest["files"], list)):
        raise ValidationError("Invalid artifact manifest schema.")
    if "git_commit" in manifest and (not isinstance(manifest["git_commit"], str)
                                     or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", manifest["git_commit"])):
        raise ValidationError("Invalid Git commit provenance.")
    paths = []
    for entry in manifest["files"]:
        if (not isinstance(entry, dict) or entry.keys() != {"path", "size", "sha256"}
                or type(entry["size"]) is not int or entry["size"] < 0
                or not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValidationError("Invalid artifact manifest file entry.")
        paths.append(entry["path"])
    ordered, tree = _selection(paths)
    if paths != ordered:
        raise ValidationError("Artifact manifest paths must be in deterministic order.")
    return tree


def verify_artifacts(bundle: Path):
    """Validate the manifest and exact bundle contents without modifying them."""
    root = _directory(bundle)
    with _open_regular(root / MANIFEST) as stream:
        manifest = read_json(stream, "artifact manifest")
    tree = _validate_manifest(manifest)
    expected = {entry["path"]: entry for entry in manifest["files"]}
    pending = [(root, tree)]
    found = set()
    while pending:
        directory, node = pending.pop()
        for path in directory.iterdir():
            relative = path.relative_to(root).as_posix()
            if relative == MANIFEST:
                continue
            info = _mode(path)
            child = node.children.get(_component_key(path.name))
            if child is None or child.name != path.name:
                raise ValidationError(f"Unexpected artifact bundle entry: {relative}")
            if not child.is_file and stat.S_ISDIR(info.st_mode):
                pending.append((path, child))
            elif child.is_file and stat.S_ISREG(info.st_mode):
                with _open_regular(path) as stream:
                    measurement = _measure(stream)
                if {"path": relative, **measurement} != expected[relative]:
                    raise ValidationError(f"Artifact integrity mismatch: {relative}")
                found.add(relative)
            else:
                raise ValidationError(f"Unexpected artifact bundle entry: {relative}")
    if missing := expected.keys() - found:
        raise ValidationError(f"Missing artifact file: {min(missing)}")
    return manifest
