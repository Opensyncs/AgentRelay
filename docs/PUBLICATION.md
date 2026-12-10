# Release and publication procedure

AgentRelay 0.2.0b1 is a feature-frozen public beta candidate. Independent
human usability testing is deferred until external users are available;
the technical gates remain mandatory. No public release or upload is
authorized by this document.

## Local verification

1. Use a clean byte-verified selection based on the externally verified
   rc1 publication tree. Permit only version, packaging metadata and
   public documentation changes. Preserve all 160 regression cases,
   original verification assertions (with the exact beta version updated),
   database and interchange compatibility, and explicit human approval.
2. Run the full regression suite on Windows Python 3.11–3.14 and local
   Linux where available: `python -m unittest discover -s tests -v`.
3. Provision a disposable build environment with `build`, `twine`,
   `setuptools>=77`, `wheel` and a local build wheelhouse. Run
   `python -m build --outdir NEW_DIST_DIRECTORY` and
   `python -m twine check --strict` on the exact generated wheel and sdist.
4. Run `python scripts/verify_artifacts.py NEW_DIST_DIRECTORY
   --wheelhouse LOCAL_WHEELHOUSE` under each local interpreter. Both
   artifacts install independently offline with no runtime dependencies.
5. Record actual results, SHA-256 hashes, metadata and archive membership.
   Audit source and archives for private information and internal history.

## Private verification gate

After explicit authorization, copy only the reviewed beta changes into
the existing isolated private publication checkout, preserving its
two-commit rc1 history. Verify every staged blob and push a new commit
without force-pushing. Confirm private visibility and the exact remote
tree. Run all eight Windows/Ubuntu Python 3.11–3.14 CI jobs on that commit,
with unchanged smoke checks except the expected beta version.
Require successful regression, build, strict metadata and wheel/sdist
installation results; document platform skips. Obtain technical acceptance
of the exact beta checkpoint and artifacts. A previous rc1 pass is not
a beta CI pass. Stop and investigate any failures.

## Final publication (only after explicit authorization)

1. Confirm the approved beta commit, clean publication checkout, successful
   beta CI, license, repository ownership, exact wheel/sdist hashes and
   sanitized source/history. The private repository is `Opensyncs/AgentRelay`;
   never push the internal development repository.
2. Recheck the provisional PyPI name `agentrelay-coordinator` and version
   availability at `https://pypi.org/pypi/agentrelay-coordinator/json`.
   A 404 is not a reservation. Confirm account ownership and publishing
   authorization. Do not upload if the name is unavailable.
3. Prepare release notes describing the beta, technical results, limitations,
   deferred human evaluation and feedback process in [BETA.md](BETA.md).
   Enable private vulnerability reporting and check issue templates.
4. Obtain explicit approval for public visibility, GitHub prerelease and
   PyPI upload. Verify the authenticated GitHub account with `gh api user
   --jq .login`. From the isolated publication checkout, after approval:
   `gh repo edit Opensyncs/AgentRelay --visibility public
   --accept-visibility-change-consequences`. Verify visibility and remote
   commit. Create the prerelease against the exact approved commit:
   `gh release create v0.2.0b1 --repo Opensyncs/AgentRelay
   --target APPROVED_BETA_SHA --prerelease --title "AgentRelay 0.2.0b1"
   --notes-file APPROVED_RELEASE_NOTES WHEEL SDIST SHA256SUMS`.
   Replace placeholders with the approved paths and commit.
5. Upload only the two approved files with
   `python -m twine upload --repository pypi WHEEL SDIST`.
   Use scoped credentials supplied securely to Twine or separately
   configured trusted publishing; never place tokens in commands or logs.
   Recheck hashes immediately before upload, and do not use a wildcard
   that might select older artifacts. If either service fails, record its
   actual state and resolve before retrying; uploaded versions cannot
   simply be overwritten.
6. Verify the GitHub prerelease tag/commit and downloadable asset hashes,
   PyPI metadata and file hashes, and a clean installation using
   `python -m pip install --pre --no-deps agentrelay-coordinator==0.2.0b1`.
   Verify the CLI version, doctor and installed smoke workflow.
7. Gather real user feedback. Stable `0.2.0` requires separate evaluation,
   a fresh versioned build and verification, and explicit approval.
