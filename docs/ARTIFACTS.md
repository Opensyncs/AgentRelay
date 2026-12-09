# Portable artifact exports and review bundles

Milestone 2.5 (AR-UX-06) provides standalone commands for copying selected
project files and verifying their integrity before independent review.
They need no AgentRelay workspace, database or project ID. Use the CLI
from your installed environment or substitute `python -m agentrelay` in
offline source mode.

## Export selected working files

Choose a source root, each intended relative file, and a new output
directory whose parent already exists.

```text
agentrelay artifact export --root . --file README.md --file "docs/Review notes.md" --file images/result.bin --out review-bundle
agentrelay artifact verify review-bundle
```

The examples use placeholders for project files; select files that
actually exist. Repeat `--file` once per file, with forward slashes on
both Windows and Linux. Quote names containing spaces or shell metacharacters
and use `--file=NAME` for a name beginning with `-`. There is no globbing,
directory recursion or automatic inclusion of modified, tracked or
untracked files. Only explicitly chosen files are copied. Use a separately
created validated database backup if database evidence is needed.

The files are read and written in binary mode with bounded chunks; there
is no decoding, newline conversion, transformation or execution.
Unicode names, binary files, empty files, CRLF and LF are preserved.
The export creates only the selected file paths, necessary parent directories
and `manifest.json`. A destination file, directory or dangling link already
at the requested location is a conflict. Choose another output name.

## Export exact committed Git files (optional)

For review of a checkpoint, prefer committed blobs over a working checkout:

```text
agentrelay artifact export --root . --commit HEAD --file README.md --file src/agentrelay/dependencies.py --out checkpoint-review
agentrelay artifact verify checkpoint-review
```

`--root` must select the local repository root. `--commit` accepts a local
Git revision resolving to a commit (use an immutable full commit ID for
repeatable review); the manifest records the resolved object ID.
Each path is matched literally in that commit and must name a regular blob.
Directories, symlink entries, gitlinks/submodules, missing paths and files
present only in the working tree are rejected. Git reads raw blob bytes
without checkout, archive filters, worktree conversion or a remote fetch.
Dirty working files and the index are not exported in this mode. This
preserves the exact committed line endings even when a Windows checkout
would convert them. Git is invoked only in this mode and must already be
installed locally. Verification needs only Python and the bundle.

## Manifest schema

The standalone artifact manifest has version 1 (separate from interchange
and database versions). Example for an empty file:

```json
{
  "files": [
    {
      "path": "empty.txt",
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "size": 0
    }
  ],
  "schema_version": 1
}
```

Paths are relative to the bundle root, using `/`; `size` is the byte count,
and `sha256` is a lowercase hex digest of the exact bytes. Committed exports
include the optional `git_commit` field (full lowercase SHA-1 or SHA-256
object ID). Export sorts entries by path in Unicode code-point order and
uses deterministic UTF-8 JSON (ASCII escapes for non-ASCII characters,
sorted keys and a final LF). No timestamps, absolute paths or host-specific
metadata are included. Identical selections and bytes with identical
provenance produce identical manifests regardless of selection order.
The manifest is limited to 2 MiB; split very large selections into separate
bundles. File contents are streamed and are not subject to that document limit.

## Verify and transfer a review bundle

1. Export the exact files the reviewer needs, including scope and actual
   evidence. Inspect the manifest and confirm the selection.
2. Verify the bundle locally. Transfer the whole directory, including
   `manifest.json`, using a byte-preserving transfer.
3. The receiver verifies the received directory before using its contents.
   The verifier checks the manifest schema and path uniqueness, all sizes
   and hashes, and the exact file and directory membership. Missing,
   altered and unexpected entries fail verification, as do symbolic links
   or reparse points. It does not repair, execute or modify files.
4. Retain the received bundle intact. If reviewing code, make a separate
   working copy for build products or test caches; adding even an empty
   directory invalidates the original bundle membership.

Export and verification print the manifest as JSON on stdout. Success
exits 0; invalid selection/manifest or integrity mismatch exits 2;
existing destination exits 3; storage or Git execution failures exit 1.
Diagnostics are written to stderr.

## Path and storage rules

- Paths must be UTF-8, relative file names with no empty, `.` or `..`
  component, drive/absolute path, backslash, wildcard, control character
  or Windows-invalid name. Windows device names, trailing spaces/dots,
  duplicate paths, case/Unicode-normalization aliases and file/directory
  collisions are rejected to improve cross-platform portability.
- Every filename or directory component is limited to **255 UTF-8 bytes**.
  A complete relative file path, including `/` separators, is limited to
  **1,024 UTF-8 bytes** and **32 directory components** (not counting the
  final filename). These are byte limits, not character counts, and apply
  identically to working-file selection, Git selection and manifest
  verification. For example, 85 three-byte Unicode characters fit in a
  component, but adding one ASCII byte exceeds the limit. The selected
  filesystem and absolute source/destination roots can impose shorter
  platform-specific limits.
- Path validation rejects oversized paths before indexing them and shares
  common directory components rather than storing growing prefixes.
  The 2 MiB manifest limit also bounds selection indexing: the sum of
  path bytes and 64 digest bytes per file must fit that budget, and the
  final encoded manifest must fit the original limit. Existing schema-1
  bundles within the portable limits remain valid without re-export or
  rewriting their manifests. Older bundles exceeding these limits are
  rejected; select shorter portable paths if a new bundle is needed.
- The top-level `manifest.json` name and relative `.git` / `.agentrelay`
  path components are reserved. Source and bundle paths must not traverse
  filesystem links or reparse points within the selected root. Only regular
  files are accepted; no file permissions, links, timestamps or other
  filesystem metadata are exported.
- Export reserves a new destination directory and creates files exclusively.
  It writes the manifest last and cleans up its created paths on ordinary
  failure or interruption. If power loss or a forced termination leaves an
  unfinished directory, inspect it and retry to a new destination. No
  existing bundle is automatically repaired or replaced.
- Use trusted, quiescent source and destination directories; this is not a
  filesystem sandbox or an atomic snapshot of an actively changing tree.
  The verifier establishes integrity relative to the received manifest,
  not authenticity, completeness of the selected project history or trust
  in the file author. Keep the expected manifest or its independently
  communicated digest if tampering with both content and manifest is a concern.

All documents, scripts and binaries remain data. A successful verification
does not approve a task, authenticate a reviewer or run reported checks.
Human review and confirmation remain separate.
