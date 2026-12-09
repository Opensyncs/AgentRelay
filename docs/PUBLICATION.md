# Release and publication procedure

AgentRelay 0.2.0rc1 is an unpublished, feature-frozen candidate.
This procedure prepares release verification. Creating a repository,
pushing commits, dispatching remote CI, tagging a public release or
uploading a package requires separate maintainer authorization.

## Local verification

1. Use a clean checkout or a byte-verified selected source bundle.
   Run `python -m unittest discover -s tests -v` with the package
   installed or `PYTHONPATH=src`.
2. In a disposable build environment, provision build tools (`build`,
   `twine`, `setuptools>=77`, `wheel`) and a local wheelhouse containing
   build dependencies. Provisioning may require package-index access;
   these are not runtime dependencies.
3. Run `python -m build --outdir NEW_DIST_DIRECTORY`, then
   `python -m twine check --strict` on the two exact generated files.
4. Run `python scripts/verify_artifacts.py NEW_DIST_DIRECTORY
   --wheelhouse LOCAL_WHEELHOUSE`. Both artifacts install independently
   in fresh environments with `--no-index --no-deps`; the sdist build
   uses only the supplied local build wheels.
5. Record artifact hashes, check package metadata and members, and
   verify the clean installed CLI. Do not mix old wheels with the new
   candidate. Review the actual results and limitations before release.

## Publication gates (pending)

- Review and approve the candidate, sanitized documentation and
  distribution name. Check `https://pypi.org/pypi/agentrelay-coordinator/json`;
  a 404 is an observation, not a reservation or ownership guarantee.
- Confirm the exact GitHub handle for the maintainer's main account,
  the intended repository
  name, visibility, licensing and ownership. The handle and repository
  are not assumed.
- Preserve the complete internal Git history. It includes local
  execution transcripts and environment-specific information. Review
  history separately before any push. The recommended public seed is a
  new, explicitly reviewed source snapshot with only public guides,
  sanitized examples, source, tests, CI and packaging files; exclude local
  review reports, raw evidence, workspaces, backups and private material.
  Do not push the internal branch merely because the current package
  archive is clean. The maintainer must explicitly approve the chosen
  history/publication strategy.
- After authorization, create the repository under the confirmed account,
  initially private if desired, and push only the approved publication
  history. Run all eight Windows/Linux Python 3.11–3.14 CI jobs in the
  checked-in workflow. Confirm actual results, artifact installation and
  explicit skips. Native Linux results are not inferred from WSL.
- Enable private vulnerability reporting, confirm issue and PR templates,
  and obtain independent technical and human usability review. Resolve
  any release-blocking findings in a new candidate.
- Recheck the package name and exact release file hashes immediately
  before any authorized upload. Use the maintainer's PyPI account with
  scoped publishing credentials kept outside the repository, or configure
  trusted publishing separately. Do not put tokens in commands, files or
  logs. Select the approved wheel and sdist explicitly; never upload a
  wildcard including obsolete distributions.
- Obtain separate approval to publish the GitHub release and PyPI
  candidate. Publish `0.2.0rc1` as a prerelease only if authorized.
  Promotion to `0.2.0` requires a fresh versioned build, verification
  and approval; do not rename an rc1 archive or reuse its hash.

No remote action is part of local release verification.
