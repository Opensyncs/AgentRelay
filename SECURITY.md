# Security policy

## Supported versions

AgentRelay is preparing its initial 0.2.0 release using candidate 0.2.0rc1.
After publication, security fixes will initially target the latest 0.2.x
version. Earlier development checkpoints are not supported releases.

## Reporting a concern

After the GitHub repository is published, use its private vulnerability reporting feature under **Security → Report a vulnerability**, once the maintainer enables it. If private reporting is unavailable, contact the maintainer through a known private channel. Do not post sensitive details, credentials, project memory or private assistant transcripts in a public issue or pull request.

Include the affected version, operating system, Python version, expected and observed behavior, and a minimal sanitized description sufficient to understand the problem. The maintainer will acknowledge and triage reports as available; no specific response-time guarantee is made.

## Security model and limitations

- The CLI runs locally and does not contact AI providers, start assistant processes, execute imported content, or apply proposed patches.
- Imported JSON is untrusted data. Record shape, version, bounds, identifiers, revision bindings and hashes are validated, and terminal control characters are escaped in displays.
- Human decisions require explicit confirmation and are revalidated against the current task and reviews. Labels and local confirmations are workflow controls, not authentication.
- SHA-256 identifies frozen content; it is not a signature or proof that a claimed test ran.
- The local database and backup files may contain private data. Confidentiality and runtime integrity rely on operating-system access controls. A person with direct database write access can alter records.
- Backups validate known schema, database integrity, references and record bindings; they are not encrypted or tamper-proof and do not constitute a comprehensive semantic audit.
- AgentRelay is an ordinary software development coordination tool. Autonomous offensive security workflows are outside its scope.

See [architecture](docs/ARCHITECTURE.md) and [backup guidance](docs/BACKUPS.md) for details.
