# Changelog

All notable changes to AgentRelay will be documented here. Versions follow semantic versioning; the project is initially an alpha release.

## 0.2.0b1 — Public beta candidate

- Version and package maturity metadata updated for the beta; no new runtime
  features. Retains the rc1 Windows installation diagnostic correction.
- Independent first-time user testing is deferred until external users
  are available. Feedback is invited; usability targets are unverified.
- Publication requires successful beta-specific verification and explicit approval.

## 0.2.0rc1 — Unpublished release candidate

The v0.2 features are frozen for release verification. External CI,
independent release review, new-user testing and publication remain pending.

### Added

- Workspace-independent `doctor` with read-only Python/installation/PATH diagnostics and text or JSON output.
- Unique workspace-local short CLI IDs, collision-aware human-readable displays, consistent full-ID JSON and identifier-only output for chaining.
- File/stdin memory and task input, stdin JSON proposal/review imports, and stdout JSON/Markdown/text exports with document bytes separated from diagnostics.
- Same-project task prerequisites requiring recorded human approval, derived blocked-task views, immutable revision dependency sets and audited changes; additive SQLite schema 4 with validated legacy migration and backup/restore.
- Workspace-independent artifact export and integrity verification: explicitly selected byte-preserving files, deterministic relative-path SHA-256 manifests and optional exact committed Git blobs (AR-UX-06).

### Fixed

- Enforce shared UTF-8 component, relative path and directory depth limits with bounded component-based artifact indexing (AR-UX-06).

- Preserve validated, non-overwriting snapshots before live legacy upgrades; `backup` itself no longer migrates the workspace (AR-M24-01).
- Validate complete dependency-related revision histories, exact revision-start and workspace-wide record-bound audit events, lifecycle and dependency-change ordering, and human approval gates in backups and restoration (AR-M24-02).
- Reject an explicitly empty inline task description combined with `--description-file`, before discovery or input reads, consistently across supported Python versions (AR-M23-01).
- Resolve short identifier prefixes before persistent legacy workspace upgrades; ambiguous selections leave schema and records unchanged (AR-M22-01).
- Accept UTC interchange timestamps with more than six fractional-second digits, preserving their exact strings, canonical record hashes and existing database schema. Earlier v0.1 readers may reject the expanded precision.

## 0.1.0 — Unreleased

### Added

- Local Python CLI and versioned SQLite workspaces, with project metadata and migration support.
- Persistent project tasks, immutable revisions, priorities, requirements, acceptance criteria and human-selected assignment.
- Versioned project memory and explicit context selection for handoffs.
- Provider-independent JSON handoffs, proposals, review requests and reviews; Markdown and plain-text export wrappers.
- Independent review comparison, structured findings and criterion assessments, confirmed human decisions, and stale-revision protection.
- Workspace dashboard, readable summaries, task search/filter/sort and prefilled response templates.
- Validated, non-overwriting SQLite backup and restoration.
- Quick-start demonstration, documentation, MIT license and contribution/security guidance.
- Windows/Linux CI definition, clean-install verification scripts and wheel/source distribution packaging.

### Release verification fixes

- Reject invalid schema versions, inconsistent backup record bindings and decision review sets, missing human decisions and malformed stored task content.
- Preserve readable CLI output on narrow terminal encodings and treat interrupted confirmation as cancellation.
- Recheck the opened import descriptor and avoid waiting on non-regular files.
- Expose `agentrelay --version`.

### Compatibility and limitations

- Python 3.11–3.14 are the initial supported/test matrix targets. The database schema remains version 3; existing schema 1 and 2 workspaces can upgrade.
- Distribution name is provisionally `agentrelay-coordinator` because the original PyPI name is occupied. CLI and Python import name remain `agentrelay`.
- The application is offline and has no third-party runtime dependencies. It does not execute assistant-proposed work, verify reported test results, or communicate with providers.
- Initial publication remains subject to maintainer approval and external CI verification.
