"""Human-operated command-line interface."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from . import __version__
from .errors import AgentRelayError, ConflictError, StorageError, ValidationError
from .artifacts import export_artifacts, verify_artifacts
from .diagnostics import diagnose, render_diagnostics
from .identifiers import Identifiers
from .projects import Project, ProjectRepository
from .interchange import PRIORITIES, digest, read_json, read_text, strings
from .tasks import STATUSES, TASK_SORTS, TaskRepository, TaskRevision
from .memory import MemoryRepository
from .reviews import ReviewRepository
from .backup import backup_workspace, restore_workspace
from .dashboard import dashboard, render_dashboard
from .presentation import (
    EXPORT_FORMATS, proposal_summary, response_template, safe_text as _safe_text,
    task_list, task_summary,
)
from .workspace import discover, initialize


def _show_project(project: Project, identifiers) -> None:
    print(f"ID: {identifiers.short('project', project.id)}")
    print(f"Name: {_safe_text(project.name)}")
    print(f"Description: {_safe_text(project.description)}")
    print(f"Created: {project.created_at}")
    print(f"Updated: {project.updated_at}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentrelay")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--workspace", type=Path, help="Explicit workspace root")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Diagnose Python, installation and PATH without a workspace")
    doctor.add_argument("--format", choices=("text", "json"), default="text")
    artifact = commands.add_parser("artifact", help="Export and verify explicitly selected files")
    artifact_actions = artifact.add_subparsers(dest="action", required=True)
    artifact_export = artifact_actions.add_parser("export", help="Create a new portable review bundle")
    artifact_export.add_argument("--root", type=Path, required=True, help="Source directory (repository root for Git)")
    artifact_export.add_argument("--file", action="append", required=True, help="Relative file path using / (repeatable)")
    artifact_export.add_argument("--out", type=Path, required=True, help="New destination directory")
    artifact_export.add_argument("--commit", help="Optional local Git revision; export exact committed blobs")
    artifact_verify = artifact_actions.add_parser("verify", help="Check a bundle against manifest.json")
    artifact_verify.add_argument("bundle", type=Path)
    init = commands.add_parser("init", help="Initialize a local workspace")
    init.add_argument("--name", help="Workspace display name")
    _output_format(init, default="text", text=True)
    status = commands.add_parser("status", help="Show the current workspace")
    _output_format(status, default="text", text=True)
    overview = commands.add_parser("dashboard", help="Show tasks, pending reviews and recent decisions")
    overview.add_argument("--format", choices=("text", "json"), default="text")
    overview.add_argument("--recent", type=int, default=5, help="Number of recent decisions, 0–100")
    backup = commands.add_parser("backup", help="Create a validated SQLite workspace snapshot")
    backup.add_argument("--out", type=Path, required=True)
    backup.add_argument("--format", choices=("text", "json"), default="text")
    restore = commands.add_parser("restore", help="Restore a snapshot into a separate directory")
    restore.add_argument("file", type=Path)
    _output_format(restore, default="text", text=True)
    project = commands.add_parser("project", help="Manage project metadata")
    actions = project.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--description", default="")
    _output_format(create, default="text", text=True)
    _output_format(actions.add_parser("list"), default="text", text=True)
    show = actions.add_parser("show")
    show.add_argument("project_id")
    _output_format(show, default="text", text=True)
    update = actions.add_parser("update")
    update.add_argument("project_id")
    update.add_argument("--name")
    update.add_argument("--description")
    _output_format(update, default="text", text=True)
    task = commands.add_parser("task", help="Manage task revisions")
    task_actions = task.add_subparsers(dest="action", required=True)
    create_task = task_actions.add_parser("create")
    create_task.add_argument("--project", required=True)
    _task_fields(create_task, creating=True)
    create_task.add_argument("--reason", help="Optional human rationale for the initial revision")
    _output_format(create_task, text=True)
    list_tasks = task_actions.add_parser("list")
    _task_filters(list_tasks)
    list_tasks.add_argument("--search", help="Literal search across task content")
    search_tasks = task_actions.add_parser("search")
    search_tasks.add_argument("search")
    _task_filters(search_tasks)
    show_task = task_actions.add_parser("show")
    show_task.add_argument("task_id")
    show_task.add_argument("--revision", type=int)
    _output_format(show_task, text=True)
    task_summary_parser = task_actions.add_parser("summary")
    task_summary_parser.add_argument("task_id")
    task_summary_parser.add_argument("--revision", type=int)
    _output_format(task_summary_parser, default="text", text=True)
    update_task = task_actions.add_parser("update")
    update_task.add_argument("task_id")
    _task_fields(update_task, creating=False)
    update_task.add_argument("--reason", help="Human rationale for a new revision")
    _output_format(update_task, text=True)
    history = task_actions.add_parser("history")
    history.add_argument("task_id")
    dependency_history = task_actions.add_parser("dependency-history", help="Show audited prerequisite changes")
    dependency_history.add_argument("task_id")
    handoff = commands.add_parser("handoff", help="Manually export a task snapshot")
    handoff_actions = handoff.add_subparsers(dest="action", required=True)
    export = handoff_actions.add_parser("export")
    export.add_argument("task_id")
    export.add_argument("--out", type=Path, required=True, help="Destination file or - for stdout")
    export.add_argument("--revision", type=int)
    export.add_argument("--memory", action="append", help="Explicit memory ID (repeatable)")
    export.add_argument("--format", choices=EXPORT_FORMATS, default="json")
    preview = handoff_actions.add_parser("preview")
    preview.add_argument("task_id")
    preview.add_argument("--revision", type=int)
    preview.add_argument("--memory", action="append")
    proposal = commands.add_parser("proposal", help="Manage imported proposals")
    proposal_actions = proposal.add_subparsers(dest="action", required=True)
    import_proposal = proposal_actions.add_parser("import")
    import_proposal.add_argument("file", type=Path, help="UTF-8 JSON file or - for stdin")
    _output_format(import_proposal, text=True)
    show_proposal = proposal_actions.add_parser("show")
    show_proposal.add_argument("proposal_id")
    _output_format(show_proposal, text=True)
    proposal_summary_parser = proposal_actions.add_parser("summary")
    proposal_summary_parser.add_argument("proposal_id")
    _output_format(proposal_summary_parser, default="text", text=True)
    proposal_template = proposal_actions.add_parser("template")
    proposal_template.add_argument("task_id")
    proposal_template.add_argument("--revision", type=int)
    memory = commands.add_parser("memory", help="Manage project memory")
    memory_actions = memory.add_subparsers(dest="action", required=True)
    add_memory = memory_actions.add_parser("add")
    add_memory.add_argument("--project", required=True)
    add_memory.add_argument("--title", required=True)
    _memory_body(add_memory, required=True)
    _output_format(add_memory, text=True)
    list_memory = memory_actions.add_parser("list")
    list_memory.add_argument("--project", required=True)
    _output_format(list_memory, text=True)
    show_memory = memory_actions.add_parser("show")
    show_memory.add_argument("entry_id")
    _output_format(show_memory, text=True)
    update_memory = memory_actions.add_parser("update")
    update_memory.add_argument("entry_id")
    update_memory.add_argument("--title")
    _memory_body(update_memory, required=False)
    _output_format(update_memory, text=True)
    archive_memory = memory_actions.add_parser("archive")
    archive_memory.add_argument("entry_id")
    _output_format(archive_memory, text=True)
    review = commands.add_parser("review", help="Manually exchange independent reviews")
    review_actions = review.add_subparsers(dest="action", required=True)
    review_export = review_actions.add_parser("export")
    review_export.add_argument("task_id")
    review_export.add_argument("--proposal", help="Proposal ID (defaults to the current proposal)")
    review_export.add_argument("--out", type=Path, required=True, help="Destination file or - for stdout")
    review_export.add_argument("--format", choices=EXPORT_FORMATS, default="json")
    review_import = review_actions.add_parser("import")
    review_import.add_argument("file", type=Path, help="UTF-8 JSON file or - for stdin")
    _output_format(review_import, text=True)
    review_show = review_actions.add_parser("show")
    review_show.add_argument("review_id")
    _output_format(review_show, text=True)
    for action in ("list", "compare", "template"):
        command = review_actions.add_parser(action)
        command.add_argument("proposal_id")
        if action == "list":
            _output_format(command, text=True)
    decision = commands.add_parser("decision", help="Record an explicit human decision")
    decisions = decision.add_subparsers(dest="action", required=True)
    for action in ("approve", "request-changes", "reject"):
        command = decisions.add_parser(action)
        command.add_argument("task_id")
        command.add_argument("--proposal", required=action != "reject")
        command.add_argument("--human", required=True, help="Human decision-maker label")
        command.add_argument("--explanation", help="Optional explanation")
        _output_format(command, default=None)
    decision_history = decisions.add_parser("history")
    decision_history.add_argument("task_id")
    _output_format(decision_history)
    return parser


def _output_format(parser, *, default="json", text=False):
    parser.add_argument("--format", choices=("json", "id", "text") if text else ("json", "id"),
                        default=default, help="Output format (id prints full UUIDs, one per line)")


def _task_fields(parser, *, creating):
    parser.add_argument("--title", required=creating)
    description = parser.add_mutually_exclusive_group()
    # Preserve the distinction between an omitted and an explicitly empty option.
    description.add_argument("--description", default=None)
    description.add_argument("--description-file", type=Path, help="UTF-8 text file or - for stdin")
    requirements = parser.add_mutually_exclusive_group()
    requirements.add_argument("--requirement", dest="requirements", action="append")
    requirements.add_argument("--requirements-file", type=Path, help="UTF-8 JSON string array or - for stdin")
    requirements.add_argument("--clear-requirements", dest="requirements",
                              action="store_const", const=[])
    criteria = parser.add_mutually_exclusive_group(required=creating)
    criteria.add_argument("--criterion", dest="acceptance_criteria", action="append")
    criteria.add_argument("--criteria-file", type=Path, help="UTF-8 JSON string array or - for stdin")
    parser.add_argument("--priority", choices=PRIORITIES, default="normal" if creating else None)
    assignee = parser.add_mutually_exclusive_group()
    assignee.add_argument("--assignee")
    assignee.add_argument("--unassign", action="store_true")
    dependencies = parser.add_mutually_exclusive_group()
    dependencies.add_argument("--depends-on", action="append",
                              help="Prerequisite task ID (repeatable; replaces the set on update)")
    if not creating:
        dependencies.add_argument("--clear-dependencies", dest="depends_on",
                                  action="store_const", const=[])


def _memory_body(parser, *, required):
    body = parser.add_mutually_exclusive_group(required=required)
    body.add_argument("--body")
    body.add_argument("--body-file", type=Path, help="UTF-8 text file or - for stdin")


def _input_source(path):
    if path != Path("-"):
        return path
    stream = getattr(sys.stdin, "buffer", None)
    if stream is None:
        raise ValidationError("Stdin requires a binary stream.")
    return stream


def _export_destination(path):
    if path != Path("-"):
        return path
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        raise ValidationError("Stdout requires a binary stream.")
    # Avoid a buffered write being retried at interpreter shutdown after a
    # broken pipe. No text is written to stdout on this document path.
    return getattr(stream, "raw", stream)


def _export_metadata(args, record):
    _show_record(record, stream=sys.stderr if args.out == Path("-") else None)


def _task_file_fields(args, fields):
    if args.description_file is not None:
        fields["description"] = read_text(_input_source(args.description_file), "description")
    if args.requirements_file is not None:
        fields["requirements"] = strings(
            read_json(_input_source(args.requirements_file), "requirements"), "requirements")
    if args.criteria_file is not None:
        fields["acceptance_criteria"] = strings(
            read_json(_input_source(args.criteria_file), "acceptance criteria"),
            "acceptance criteria", required=True)


def _task_filters(parser):
    parser.add_argument("--project", help="Restrict to a project UUID (defaults to all projects)")
    parser.add_argument("--status", choices=(*STATUSES, "blocked"))
    parser.add_argument("--priority", choices=PRIORITIES)
    parser.add_argument("--assignee")
    parser.add_argument("--sort", choices=TASK_SORTS, default="created")
    parser.add_argument("--descending", action="store_true")
    _output_format(parser, text=True)


def _show_record(record, *, stream=None):
    # ASCII JSON escapes control characters and is portable across terminal encodings.
    print(json.dumps(record, ensure_ascii=True, indent=2), flush=True, file=stream)


def _output(record, format, *, text=None, id_field="id"):
    if format == "id":
        for row in record if isinstance(record, list) else [record]:
            print(row[id_field])
    elif format == "text":
        print(text())
    else:
        _show_record(record)


def _resolve_arguments(args, identifiers):
    for field, kind in (("project", "project"), ("project_id", "project"),
                        ("task_id", "task"), ("entry_id", "memory"),
                        ("proposal", "proposal"), ("proposal_id", "proposal"),
                        ("review_id", "review")):
        value = getattr(args, field, None)
        if value is not None:
            setattr(args, field, identifiers.resolve(kind, value))
    for field, kind in (("memory", "memory"), ("depends_on", "task")):
        values = getattr(args, field, None)
        if values is not None:
            setattr(args, field, [identifiers.resolve(kind, value) for value in values])


def _task_output(record, format, identifiers):
    if format == "id":
        print(record["task"]["id"])
    else:
        _output(record, format, text=lambda: task_summary(record, identifiers.short))


def _memory_text(records, identifiers):
    lines = []
    for row in records:
        lines.append(f"{identifiers.short('memory', row['id'])}  "
                     f"{_safe_text(row['title'])} (r{row['current_revision']})"
                     + (" [archived]" if row["archived"] else ""))
        if "body" in row:
            lines.append(_safe_text(row["body"]))
    return "\n".join(lines) or "No memory entries."


def _review_text(records, identifiers):
    return "\n".join(
        f"{identifiers.short('review', row['id'])}  "
        f"{_safe_text(row['payload']['reviewer'])} [{row['payload']['verdict']}] "
        f"{_safe_text(row['payload']['summary'])}"
        for row in records
    ) or "No reviews."


def _task_command(args, repository, identifiers):
    if args.action in ("create", "update"):
        fields = {key: getattr(args, key) for key in TaskRevision.__dataclass_fields__}
        _task_file_fields(args, fields)
        if args.action == "create":
            if fields["description"] is None:
                fields["description"] = ""
            fields["requirements"] = fields["requirements"] or []
            record = repository.create(args.project, TaskRevision(**fields),
                                       depends_on=args.depends_on, rationale=args.reason)
        else:
            changes = {key: value for key, value in fields.items() if value is not None}
            if args.unassign:
                changes["assignee"] = None
            record = repository.update(args.task_id, rationale=args.reason,
                                       depends_on=args.depends_on, **changes)
        _task_output(record, args.format, Identifiers(repository.workspace))
    elif args.action in ("list", "search"):
        rows = repository.list(args.project, search=args.search, status=args.status,
                               priority=args.priority, assignee=args.assignee,
                               sort=args.sort, descending=args.descending)
        _output(rows, args.format, text=lambda: task_list(rows, identifiers.short))
    elif args.action in ("show", "summary"):
        record = repository.get(args.task_id, args.revision)
        _task_output(record, args.format, identifiers)
    elif args.action == "dependency-history":
        _show_record(repository.dependency_history(args.task_id))
    else:
        _show_record(repository.history(args.task_id))


def _review_command(args, repository, identifiers):
    if args.action == "export":
        record = repository.export(args.task_id, _export_destination(args.out), args.proposal,
                                   format=args.format)
        _export_metadata(args, {"id": record["id"], "sha256": digest(record),
                      "proposal_id": record["payload"]["proposal_id"],
                      "proposal_sha256": record["payload"]["proposal_sha256"]})
    elif args.action == "import":
        record = repository.import_review(_input_source(args.file))
        _output(record, args.format, text=lambda: _review_text([record], identifiers))
    elif args.action == "show":
        record = repository.show(args.review_id)
        _output(record, args.format, text=lambda: _review_text([record], identifiers))
    elif args.action == "list":
        rows = repository.list(args.proposal_id)
        _output(rows, args.format, text=lambda: _review_text(rows, identifiers))
    elif args.action == "template":
        _show_record(response_template(repository.get_request(args.proposal_id)))
    else:
        _show_record(repository.compare(args.proposal_id))


def _decision_command(args, repository):
    if args.action == "history":
        _output(repository.decisions(args.task_id), args.format)
        return
    target = repository.decision_target(args.task_id)
    proposal = target["proposal"]
    if args.proposal is not None and (
        proposal is None or args.proposal != proposal["proposal_id"]
    ):
        raise ConflictError("Specified proposal is not the current proposal.")
    outcome = {"approve": "approved", "request-changes": "changes_requested",
               "reject": "rejected"}[args.action]
    _show_record({"decision_preview": target, "human_label": args.human,
                  "outcome": outcome, "explanation": args.explanation},
                 stream=sys.stderr if args.format is not None else None)
    confirmation = args.action.upper()
    try:
        print(f"Type {confirmation} to record this human decision: ", end="", file=sys.stderr, flush=True)
        response = input()
    except (EOFError, KeyboardInterrupt):
        response = ""
    if response != confirmation:
        raise ConflictError("Decision cancelled; no changes recorded.")
    _output(repository.decide(target, outcome, args.human, args.explanation), args.format)


def main(argv: list[str] | None = None) -> int:
    # Human-readable output remains usable when a terminal or redirected stream
    # has a narrower encoding than the user's stored Unicode text.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = _parser().parse_args(argv)
    try:
        if sum(getattr(args, field, None) == Path("-") for field in
               ("description_file", "requirements_file", "criteria_file")) > 1:
            raise ValidationError("Only one task field may read from stdin per command.")
        if args.command == "doctor":
            data = diagnose()
            _output(data, args.format, text=lambda: render_diagnostics(data))
            return 0
        if args.command == "artifact":
            try:
                if args.action == "export":
                    manifest = export_artifacts(args.root, args.file, args.out, commit=args.commit)
                else:
                    manifest = verify_artifacts(args.bundle)
            except KeyboardInterrupt as exc:
                raise StorageError("Artifact operation interrupted.") from exc
            _show_record(manifest)
            return 0
        path = args.workspace if args.workspace is not None else Path.cwd()
        if args.command == "init":
            workspace = initialize(path, args.name)
            _output(_workspace_record(workspace), args.format,
                    text=lambda: f"Initialized workspace: {_safe_text(workspace.root)}")
            return 0
        if args.command == "restore":
            workspace = restore_workspace(path, args.file)
            _output(_workspace_record(workspace), args.format,
                    text=lambda: f"Restored workspace: {_safe_text(workspace.root)}\n"
                    "Run agentrelay dashboard in the restored directory to inspect it.")
            return 0
        workspace = discover(
            path, search_parents=args.workspace is None,
            preflight=lambda connection: _resolve_arguments(args, Identifiers(connection=connection)),
            upgrade=args.command != "backup",
            on_snapshot=lambda snapshot: print(
                f"Validated pre-upgrade snapshot: {_safe_text(snapshot)}", file=sys.stderr),
        )
        identifiers = Identifiers(workspace)
        if args.command == "backup":
            destination = backup_workspace(workspace, args.out)
            _output({"path": str(destination)}, args.format,
                    text=lambda: f"Validated backup created: {_safe_text(destination)}")
            return 0
        if args.command == "dashboard":
            data = dashboard(workspace, recent=args.recent)
            if args.format == "json":
                _show_record(data)
            else:
                print(render_dashboard(data, identifiers.short))
            return 0
        if args.command == "status":
            _output(_workspace_record(workspace), args.format,
                    text=lambda: f"Workspace: {_safe_text(workspace.name)}\n"
                    f"ID: {workspace.id[:8]}\nRoot: {_safe_text(workspace.root)}")
            return 0
        tasks = TaskRepository(workspace)
        if args.command == "task":
            _task_command(args, tasks, identifiers)
            return 0
        if args.command == "handoff":
            if args.action == "preview":
                _show_record(tasks.handoff(args.task_id, args.revision, args.memory, preview=True))
                return 0
            if args.memory:
                print("Selected memory will be included in the exported file.", file=sys.stderr)
            record = tasks.export(args.task_id, _export_destination(args.out), args.revision,
                                  args.memory, format=args.format)
            _export_metadata(args, {"id": record["id"], "sha256": digest(record),
                          "revision": record["payload"]["task_revision"]})
            return 0
        if args.command == "memory":
            memory = MemoryRepository(workspace)
            if getattr(args, "body_file", None) is not None:
                args.body = read_text(_input_source(args.body_file), "memory body", required=True)
            if args.action == "add":
                result = memory.add(args.project, args.title, args.body)
            elif args.action == "list":
                result = memory.list(args.project)
            elif args.action == "show":
                result = memory.get(args.entry_id)
            elif args.action == "update":
                result = memory.update(args.entry_id, title=args.title, body=args.body)
            else:
                result = memory.archive(args.entry_id)
            _output(result, args.format,
                    text=lambda: _memory_text(result if isinstance(result, list) else [result],
                                              Identifiers(workspace)))
            return 0
        if args.command == "proposal":
            if args.action == "import":
                record = tasks.import_proposal(_input_source(args.file))
                _output(record, args.format, text=lambda: proposal_summary(record, identifiers.short))
            elif args.action == "template":
                _show_record(response_template(tasks.get_handoff(args.task_id, args.revision)))
            else:
                record = tasks.proposal(args.proposal_id)
                _output(record, args.format, text=lambda: proposal_summary(record, identifiers.short))
            return 0
        if args.command == "review":
            _review_command(args, ReviewRepository(workspace), identifiers)
            return 0
        if args.command == "decision":
            _decision_command(args, ReviewRepository(workspace))
            return 0
        projects = ProjectRepository(workspace)
        if args.action == "create":
            project = projects.create(args.name, args.description)
        elif args.action == "show":
            project = projects.get(args.project_id)
        elif args.action == "update":
            project = projects.update(args.project_id, name=args.name, description=args.description)
        else:
            records = projects.list()
            _output([asdict(project) for project in records], args.format,
                    text=lambda: "\n".join(
                        f"{identifiers.short('project', project.id)}  {_safe_text(project.name)}"
                        for project in records
                    ) or "No projects.")
            return 0
        if args.format == "text":
            _show_project(project, Identifiers(workspace))
        else:
            _output(asdict(project), args.format)
        return 0
    except AgentRelayError as exc:
        print(f"Error: {_safe_text(str(exc))}", file=sys.stderr)
        hint = _error_hint(args)
        if hint:
            print(f"Hint: {hint}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"Error: {_safe_text(str(exc))}", file=sys.stderr)
        return 1


def _workspace_record(workspace):
    return {**asdict(workspace), "root": str(workspace.root)}


def _error_hint(args):
    action = getattr(args, "action", None)
    if args.command in ("backup", "restore"):
        return "Use an existing source and a new destination; restore into a separate existing directory."
    if args.command == "artifact":
        return "Select exact relative files and a new bundle directory; verify against the received manifest."
    if args.command == "init":
        return "Use agentrelay status to inspect an existing workspace, or choose a new directory."
    if args.command == "task":
        return "Use agentrelay task list --format text for current task IDs and statuses."
    if args.command == "project":
        return "Use agentrelay project list to find project IDs."
    if args.command == "handoff":
        if getattr(args, "out", None) == Path("-"):
            return "Retry the saved handoff to a working stdout stream or a new export file."
        return "Inspect the task with agentrelay task summary TASK_ID; use a new export filename."
    if args.command in ("proposal", "review") and action == "import":
        return ("Provide only the assistant's UTF-8 JSON response (no Markdown fences). "
                "Use the template command and preserve the exported IDs and digest.")
    if args.command == "decision":
        return "Use agentrelay review compare PROPOSAL_ID and agentrelay task summary TASK_ID."
    if args.command == "review":
        if getattr(args, "out", None) == Path("-"):
            return "Retry the saved review request to a working stdout stream or a new export file."
        return "Use agentrelay dashboard to find proposals and pending reviews."
    return None
