# AgentRelay 0.2.0b1 — beta status and feedback

This feature-frozen beta is intended to gather real-world feedback on
manual coordination of coding assistants. The prior rc1 source passed
independent technical review and the eight-job Windows/Ubuntu Python
3.11–3.14 CI matrix (1,276 passed, four platform-specific skips, zero
failures; 16 clean artifact installations passed). The beta version
requires fresh verification. No independent first-time human participant
is currently available; that evaluation is deferred until external users
are available. No human onboarding success rate or timing is claimed.

## Outstanding usability targets and known limitations

- First handoff within five minutes after Python and the artifact are
  available, PATH diagnosis within one minute, and at least 80% unassisted
  onboarding success: human validation outstanding.
- The controlled command-count comparison missed the 20% reduction target
  (71 versus 74 commands). Overall speed improvement is not established.
  Identifier-copying, timestamp and file-exchange improvements measured in
  controlled comparisons are not independent user results.
- Manual assistant exchange and explicit human confirmation remain necessary.
  Reviews and approvals do not execute changes, authenticate participants
  or prove reported tests ran.
- Editable/source installations and unusual shell PATH configurations may
  need manual diagnosis. macOS has not been independently verified.
- Local records and backups are not encrypted or tamper-proof. Back up
  workspaces before migration; older readers may reject expanded timestamp
  precision. See the security and backup guides.

## Try the beta and send feedback

Start with [the quickstart](QUICKSTART.md) in a new disposable directory.
Try a proposal, independent review and human decision as described there.
Time your first handoff from before installation; time the complete
workflow separately and note assistant/reviewer waiting time.

After the repository is publicly available, submit an issue with this
template (or use a private channel agreed with the maintainer):

- AgentRelay version, Python version, OS and shell:
- Prior AgentRelay and CLI experience:
- Installation method and doctor result:
- First-handoff elapsed time, completed without live help (yes/no):
- Workspace/project/task, proposal, review and approval outcomes:
- Full workflow elapsed time and external response wait:
- Confusion, errors, retries and assistance needed (step, expected versus
  actual behavior, resolution and time lost):
- Last completed step if incomplete:
- What was easiest and what should change first:
- Would you use it again, and why:

Include only sanitized reproducible details. Never post private project
content, databases, assistant transcripts or credentials. Report
vulnerabilities privately as described in the security policy.

Incomplete attempts and legitimate decisions not to approve are valuable
feedback. Independent human usability evidence will be assessed before
stable release; beta availability is not evidence of achieved targets.
