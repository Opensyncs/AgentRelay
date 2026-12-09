# Future local graphical interface: adoption evaluation

**Recommendation:** consider an optional lightweight interface after Phase 1 release verification and initial user feedback. Do not replace the CLI or introduce a server during this milestone.

The dashboard, paste-ready handoffs, and response templates remove much of the friction of coordinating assistants. There are still usability costs for developers who rarely use a terminal: copying UUIDs, locating exported files, comparing multiple lengthy reviews, and understanding which actions are available in each state.

| Option | Adoption benefit | Cost and constraints |
| --- | --- | --- |
| Continue CLI only | Easy installation, scripting, low maintenance; familiar to developers | Less discoverable for occasional users; manual file and UUID handling |
| Optional local desktop interface | Visual task board, file picker, copy-friendly handoffs and side-by-side reviews | UI maintenance, accessibility work, platform-specific packaging and toolkit availability |
| Local browser interface | Familiar layout and flexible presentation | Local HTTP service, browser security and request-authentication concerns, more deployment complexity |

A small optional desktop interface would likely materially improve discoverability and onboarding for users who prefer visual tools, particularly for review comparison and approval. Python's standard-library `tkinter` is a candidate, but Tk availability on Linux varies by distribution and Windows installation. A browser-based interface would introduce a server and a substantially larger trust boundary. Neither should be required to use the core.

Before committing to implementation, test the CLI onboarding with new users and collect evidence about time to first handoff, completion rate, common errors, and review-comparison difficulties. A reasonable initial target is a first handoff within five minutes after installation. If users repeatedly struggle with identifier copying or file handling, prioritize a thin desktop view using the existing application services. Preserve offline operation, explicit confirmation, escaped untrusted content, the versioned interchange contract, and all existing lifecycle rules. Any interface must never apply changes or execute imported commands.

No graphical interface has been implemented in Milestone 1.4.
