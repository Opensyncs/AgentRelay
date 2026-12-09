# Case study: coordinating HomeNode without automating approval

HomeNode is a separate local-first application for home-server monitoring.
Its development provided real usability evidence for AgentRelay v0.2.
This sanitized retrospective uses the existing development records; it
does not disclose workspace IDs, review bodies, machine paths, hardware,
network details or private project memory.

## How the workflow worked

1. The developer recorded an architecture task, selected two pieces of
   context and exported a frozen handoff for a separate assistant.
2. An actual assistant proposal and independent review were imported.
   The review recommended approval at the document level, with no
   reported execution checks. AgentRelay showed that approval was
   eligible, but did not record it. The maintainer personally confirmed
   the human decision before implementation.
3. In the subsequent resource-collector task, the maintainer used
   independent review and change requests to require multiple revisions.
   The original criteria and prior proposals/reviews remained available
   for comparison. The fifth revision addressed four targeted corrections
   while retaining the original three acceptance criteria.
4. The coordinating developer ran actual tests separately from the
   assistant-reported checks. The fifth revision's recorded evidence
   shows 30 passes and one platform-specific skip on each of three
   Windows interpreters and Ubuntu WSL 2, 16 successful interruption
   scenarios, 80 measurement comparisons against the approved thresholds,
   and installed CLI smoke verification without AgentRelay installed
   in the HomeNode runtime environments.
5. A new proposal and review request were exported for independent review.
   The dashboard showed `in_review`; the fifth revision was not approved.
   A validated coordination backup was created, but restoration of that
   real HomeNode workspace was not tested. Native Linux CI and target
   hardware performance testing remained outstanding.

The distinction matters: the first approval was a genuine human
decision, independent findings were reviewer recommendations, and the
execution numbers above were recorded developer runs. They are not
AgentRelay-run tests or final independent acceptance of HomeNode.

## Friction observed and v0.2 response

| Observed in the real project | v0.2 workflow |
| --- | --- |
| CLI not found on PATH | `agentrelay doctor` and explicit offline-source invocation |
| Repeated full UUID copying | Scoped short IDs and machine-readable ID output |
| Architecture prerequisite described only in task text | Explicit prerequisite approval gate and blocked-task view |
| Shell quoting difficulties with long Markdown context | File and stdin input, stdout exchange |
| Seven-digit UTC review timestamp rejected | Preserve supported fractional precision without changing record bytes |
| Checkout conversion changed every hash in a 15-file checkpoint transfer | Select exact committed blobs and verify portable manifests |

These are observed usability issues and implemented responses. They
do not establish how much time a new user will save. The release's
disposable v0.1/v0.2 comparison measures a controlled scripted workflow
separately; genuine new-user timing and real-project recovery fidelity
are still open.

## Separate controlled usability comparison

Both v0.1 and v0.2rc1 completed the same five-task fictional workflow,
with a revision cycle, conflicting reviews, explicit fixture confirmation,
selected context, backup and restoration. The candidate additionally
enforced prerequisite approvals and verified a portable artifact bundle.

| Observed scripted metric | v0.1 | v0.2rc1 |
| --- | ---: | ---: |
| Fully coordinated tasks | 5 | 5 |
| Full UUID arguments | 64 | 0 |
| Short-ID arguments | 0 | 70 |
| Exchange input file writes | 14 | 1 |
| Long document arguments | 1 | 0 |
| Timestamp corrections | 1 | 0 |
| Total CLI commands | 71 | 74 |
| Total elapsed seconds | 8.650 | 10.323 |

The planned 20% command-count reduction was not achieved. The maintainer
accepted this limitation for private repository preparation and external
CI testing; no command-count or overall speed improvement is claimed.
The two versions used scripted identifier capture, so the reduction in
full UUID arguments does not measure human copying effort.

Three automated quickstart trials, including fresh environment creation,
offline wheel installation and inspection of the first Markdown handoff,
took 5.767–6.274 seconds (median 5.974 seconds). This meets the machine
execution target, but human reading, typing and discovery time were
not measured. Independent human onboarding and real-project recovery
testing remain open.

## Apply the pattern to your project

Use separate workspaces for unrelated projects. Start with an architecture
task and explicit criteria. Export only the needed context, import the
proposal, request independent reviews and confirm the human decision
only after examining the evidence. Make implementation tasks depend on
the approved architecture rather than relying only on prose. Keep test
execution outside AgentRelay and export the selected evidence files
with a verified artifact manifest. Back up the coordination workspace
and test restoration into a separate directory.

See [quickstart](QUICKSTART.md), [reviews](REVIEWS.md),
[dependencies](DEPENDENCIES.md), [portable artifacts](ARTIFACTS.md) and
[backups](BACKUPS.md).

**Evidence provenance:** a sanitized summary of retained HomeNode
development records and a separate controlled AgentRelay verification
run. Original evidence and the pending review remain private; no
HomeNode data or repository was modified. Permission for public
publication of the case study and any additional source quotations
must be confirmed by the maintainer.
