# Contributing

AgentRelay aims to be useful with any coding assistant, including local models and entirely manual workflows.

## Current development stage

Review the [architecture](docs/ARCHITECTURE.md) before proposing changes. The
current scope is the feature-frozen 0.2.0rc1 release candidate (milestone 2.6).
Keep fixes focused and wait for maintainer approval before adding features.

## Development conventions

- Target Python 3.11 and later on Windows and Linux.
- Prefer the Python standard library for runtime functionality.
- Keep provider-specific integrations outside the core.
- Treat imported assistant content as untrusted data.
- Include automated tests for behavioral changes, particularly state transitions, imports, migrations, and approval integrity.
- Keep documentation and interchange format versions consistent with behavior.
- Use small, focused changes and describe how they were verified.

Use a disposable virtual environment, install the local package or configure
`PYTHONPATH` using the [README](README.md), and follow the
[quickstart](docs/QUICKSTART.md). From the root of the checkout:

```sh
python -m unittest discover -s tests -v
```

The eight-job CI workflow covers Windows and Linux on Python 3.11–3.14.
Optional Git-dependent tests skip explicitly if Git is unavailable.
Filesystem permissions can also limit symlink fixtures; report the skip
instead of changing system protections. For a reproducible bug, report
the commands, exit codes, Python/OS versions and sanitized fixture data.
For a proposed fix, include the scope, regression results and known gaps.
See the [release procedure](docs/PUBLICATION.md) for packaging checks.

Never include credentials, private project memory, or real assistant transcripts in fixtures. Use fictional examples.

Remote publication, pushing commits, and public releases require maintainer approval.
