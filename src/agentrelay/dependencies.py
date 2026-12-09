"""Revision-scoped prerequisite rules and audit validation."""

from collections import defaultdict
import json

from .errors import ConflictError, StorageError, ValidationError
from .interchange import MAX_ITEMS, identifier, validate_timestamp


def available(connection):
    return connection.execute("PRAGMA user_version").fetchone()[0] >= 4


def dependency_ids(connection, task_id, revision):
    if not available(connection):
        return []
    return [row[0] for row in connection.execute(
        """SELECT prerequisite_id FROM task_dependencies
           WHERE task_id = ? AND task_revision = ? ORDER BY prerequisite_id""",
        (task_id, revision),
    )]


def creates_cycle(graph, task_id, prerequisites):
    """Only edges out of task_id are changing; can any edge reach it?"""
    pending = list(prerequisites)
    visited = set()
    while pending:
        node = pending.pop()
        if node == task_id:
            return True
        if node not in visited:
            visited.add(node)
            pending.extend(graph.get(node, ()))
    return False


def validate_dependencies(connection, project_id, task_id, prerequisites):
    if not isinstance(prerequisites, (list, tuple)) or len(prerequisites) > MAX_ITEMS:
        raise ValidationError(f"Select at most {MAX_ITEMS} prerequisite tasks.")
    ids = [identifier(value, "prerequisite task ID") for value in prerequisites]
    if len(set(ids)) != len(ids):
        raise ValidationError("Select distinct prerequisite tasks.")
    if task_id in ids:
        raise ConflictError("A task cannot depend on itself.")
    if not ids:
        return []
    if not available(connection):
        raise ConflictError("Upgrade the workspace before adding dependencies.")
    project_tasks = {row[0] for row in connection.execute(
        "SELECT id FROM tasks WHERE project_id = ?", (project_id,),
    )}
    for prerequisite in ids:
        if prerequisite not in project_tasks:
            raise ConflictError(f"Prerequisite {prerequisite} must exist in the same project.")
    graph = defaultdict(set)
    for row in connection.execute(
        """SELECT d.task_id, d.prerequisite_id FROM task_dependencies d
           JOIN tasks t ON t.id = d.task_id AND t.current_revision = d.task_revision
           WHERE t.project_id = ?""", (project_id,),
    ):
        graph[row["task_id"]].add(row["prerequisite_id"])
    if creates_cycle(graph, task_id, ids):
        raise ConflictError("Task dependencies would create a circular dependency.")
    return sorted(ids)


def dependency_details(connection, task_id=None, revision=None):
    """Read approval state for one revision, or all current revisions."""
    result = defaultdict(list)
    if not available(connection):
        return result
    for row in connection.execute(
        """SELECT d.task_id AS dependent_id, d.prerequisite_id AS task_id, r.title, p.status,
                  p.current_revision, p.project_id = t.project_id AS same_project,
                  (SELECT id FROM decisions a WHERE a.task_id = p.id
                   AND a.task_revision = p.current_revision AND a.outcome = 'approved'
                   ORDER BY id LIMIT 1) AS approval_id
           FROM task_dependencies d JOIN tasks t ON t.id = d.task_id
           LEFT JOIN tasks p ON p.id = d.prerequisite_id
           LEFT JOIN task_revisions r ON r.task_id = p.id AND r.revision = p.current_revision
           WHERE (? IS NULL AND d.task_revision = t.current_revision)
                 OR (d.task_id = ? AND d.task_revision = ?)
           ORDER BY d.task_id, p.id""", (task_id, task_id, revision),
    ):
        detail = dict(row)
        dependent = detail.pop("dependent_id")
        if not detail.pop("same_project") or detail["title"] is None:
            raise StorageError("Stored dependency references an invalid prerequisite.")
        detail["satisfied"] = detail["status"] == "approved" and detail["approval_id"] is not None
        result[dependent].append(detail)
    return result


def blocked(task, prerequisites):
    return (task["status"] not in ("approved", "rejected")
            and any(not item["satisfied"] for item in prerequisites))


def require_approved(connection, task_id, revision):
    unmet = [item for item in dependency_details(connection, task_id, revision)[task_id]
             if not item["satisfied"]]
    if unmet:
        remaining = ", ".join(f"{item['task_id']} ({item['status']})" for item in unmet)
        raise ConflictError(f"Task is blocked; prerequisites require human approval: {remaining}.")


def validate_dependency_history(connection):
    """Validate frozen sets, audit deltas, graph history and handoff gate evidence."""
    tasks = {row["id"]: dict(row) for row in connection.execute("SELECT * FROM tasks")}
    sets = defaultdict(set)
    relevant = set()
    for row in connection.execute("SELECT * FROM task_dependencies"):
        task_id, revision, prerequisite = row["task_id"], row["task_revision"], row["prerequisite_id"]
        identifier(task_id, "dependent task ID")
        identifier(prerequisite, "prerequisite task ID")
        if task_id == prerequisite or tasks[task_id]["project_id"] != tasks[prerequisite]["project_id"]:
            raise ValidationError("Stored dependency must connect distinct tasks in the same project.")
        sets[task_id, revision].add(prerequisite)
        if len(sets[task_id, revision]) > MAX_ITEMS:
            raise ValidationError("Stored dependency set exceeds the prerequisite limit.")
        relevant.update((task_id, prerequisite))

    events = defaultdict(list)
    record_events = defaultdict(list)
    preceding_start = None
    separated_change = None
    for row in connection.execute("SELECT * FROM task_events ORDER BY id"):
        revision_key = (row["task_id"], row["task_revision"])
        events[revision_key].append(row)
        if row["record_id"] is not None:
            record_events[row["record_id"]].append(row)
        if row["kind"] == "dependencies_changed":
            relevant.add(row["task_id"])
            if preceding_start != revision_key:
                separated_change = row["id"]
        # Live creation/revision and its dependency audit share one write
        # transaction. Adjacency is between rows, regardless of gaps in IDs.
        preceding_start = revision_key if row["kind"] in ("created", "revised") else None
    audit = defaultdict(dict)
    for row in connection.execute(
        """SELECT d.*, e.kind FROM task_dependency_events d JOIN task_events e ON e.id = d.event_id"""
    ):
        if row["kind"] != "dependencies_changed":
            raise ValidationError("Stored dependency audit references the wrong task event.")
        audit[row["event_id"]][row["prerequisite_id"]] = row["action"]

    reviews = defaultdict(set)
    for row in connection.execute("SELECT id, request_id FROM reviews"):
        reviews[row["request_id"]].add(row["id"])
    decisions = defaultdict(list)
    for row in connection.execute("SELECT * FROM decisions"):
        decisions[row["task_id"], row["task_revision"]].append(row)

    starts = {}
    approvals = {}
    handoffs = {}
    revision_changes = {}
    recorded_changes = {}
    for task_id in relevant:
        revisions = list(connection.execute(
            """SELECT r.revision, r.change_rationale, h.id AS handoff_id,
                      p.id AS proposal_id, q.id AS request_id
               FROM task_revisions r LEFT JOIN handoffs h ON h.task_id = r.task_id
                   AND h.task_revision = r.revision
               LEFT JOIN proposals p ON p.handoff_id = h.id
               LEFT JOIN review_requests q ON q.proposal_id = p.id
               WHERE r.task_id = ? ORDER BY r.revision""",
            (task_id,),
        ))
        if (len(revisions) != tasks[task_id]["current_revision"]
                or any(row["revision"] != n for n, row in enumerate(revisions, 1))):
            raise ValidationError("Stored dependency revisions are inconsistent.")
        previous = set()
        previous_event = 0
        for row in revisions:
            revision = row["revision"]
            current = sets[task_id, revision]
            # Consume the exact events implied by the stored records. Every
            # record-bound event is unique across the workspace, including
            # references under another kind, task or revision.
            remaining = defaultdict(list)
            for event in events[task_id, revision]:
                remaining[event["kind"], event["record_id"]].append(event)

            def event_id(kind, record_id=None):
                matches = remaining.pop((kind, record_id), [])
                if len(matches) != 1 or (record_id is not None and len(record_events[record_id]) != 1):
                    subject = "prerequisite review" if kind == "reviewed" else "prerequisite revision"
                    raise ValidationError(f"Stored {subject} audit event for {kind} is missing, "
                                          "duplicate or misbound in the approval history.")
                validate_timestamp(matches[0]["created_at"])
                return matches[0]["id"]

            start = event_id("created" if revision == 1 else "revised")
            if start <= previous_event:
                raise ValidationError("Stored prerequisite revision is out of audit order.")
            starts[task_id, revision] = start
            last_event = start
            expected = {item: "added" for item in current - previous}
            expected.update({item: "removed" for item in previous - current})
            if expected:
                event = event_id("dependencies_changed")
                if (event <= last_event or audit[event] != expected
                        or (revision > 1 and row["change_rationale"] is None)):
                    raise ValidationError("Stored dependency change does not match its revision or audit.")
                # The exact delta above transforms the previous set into this
                # set. Replay it as one replacement, never one edge at a time.
                revision_changes[start] = recorded_changes[event] = (task_id, current)
                last_event = event

            for kind, field in (("handed_off", "handoff_id"), ("proposed", "proposal_id"),
                                ("in_review", "request_id")):
                if row[field] is None:
                    continue
                event = event_id(kind, row[field])
                if event <= last_event:
                    raise ValidationError("Stored prerequisite revision or workflow event is out of audit order.")
                last_event = event
                if kind == "handed_off":
                    handoffs[task_id, revision] = event

            required_reviews = reviews[row["request_id"]]
            review_ids = [event_id("reviewed", record_id) for record_id in required_reviews]
            if any(event <= last_event for event in review_ids):
                raise ValidationError("Stored prerequisite review events do not follow their review request.")
            last_event = max([last_event, *review_ids])

            revision_decisions = decisions[task_id, revision]
            ordered_decisions = sorted(
                (event_id(decision["outcome"], decision["id"]), decision)
                for decision in revision_decisions
            )
            outcomes = [decision["outcome"] for _, decision in ordered_decisions]
            if revision < tasks[task_id]["current_revision"]:
                allowed = [["changes_requested"]] if row["request_id"] is not None else [[]]
            else:
                # Rejection is permitted even after a change request, but
                # approval and rejection are terminal.
                allowed = [[], ["approved"], ["changes_requested"], ["rejected"],
                           ["changes_requested", "rejected"]]
            if outcomes not in allowed:
                raise ValidationError("Stored prerequisite revision has an invalid human decision sequence.")
            for event, decision in ordered_decisions:
                if (decision["proposal_id"] != row["proposal_id"]
                        or set(json.loads(decision["review_ids"])) != required_reviews):
                    raise ValidationError("Stored prerequisite decision does not match its bound reviews.")
                if event <= last_event:
                    raise ValidationError("Stored prerequisite review events do not precede human approval or revision decision.")
                last_event = event
                if decision["outcome"] == "approved" and tasks[task_id]["status"] == "approved":
                    approvals[task_id] = event
            if remaining:
                kind, _ = next(iter(remaining))
                subject = "prerequisite review" if kind == "reviewed" else "prerequisite revision"
                raise ValidationError(f"Stored {subject} has an unexpected {kind} audit event.")
            previous, previous_event = current, last_event

    for (task_id, revision), current in sets.items():
        for prerequisite in current:
            if starts[prerequisite, 1] >= starts[task_id, revision]:
                raise ValidationError("Stored dependency predates prerequisite creation.")
            if (task_id, revision) in handoffs:
                approval = approvals.get(prerequisite)
                if approval is None:
                    raise ValidationError("Stored handoff has an unapproved prerequisite.")
                if approval >= handoffs[task_id, revision]:
                    raise ValidationError("Stored handoff predates prerequisite approval.")

    # Live edits write the revision and its audit in the same transaction.
    # Checking only start order would trust that serialization in a backup:
    # a delayed removal can leave a cycle visible at another task's audit.
    for transitions in (recorded_changes, revision_changes):
        graph = {}
        for _, (task_id, prerequisites) in sorted(transitions.items()):
            if creates_cycle(graph, task_id, prerequisites):
                raise ValidationError("Stored dependency history contains a circular dependency.")
            graph[task_id] = prerequisites

    if separated_change is not None:
        raise ValidationError(f"Dependency audit event {separated_change} must immediately follow "
                              "its task revision start in workspace event order.")
