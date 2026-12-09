"""Manual review snapshots, independent recommendations and human decisions."""

import json
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from .errors import ConflictError, StorageError, ValidationError
from .interchange import canonical, digest, identifier, label, read_record, text, validate, write_export
from .storage import connect, transaction, utc_now
from .tasks import TaskRepository
from .presentation import EXPORT_FORMATS, render_exchange
from .workspace import Workspace


class ReviewRepository:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.tasks = TaskRepository(workspace)

    def _proposal(self, connection, proposal_id):
        identifier(proposal_id, "proposal ID")
        row = connection.execute(
            """SELECT p.id, p.envelope, p.digest, h.task_id, h.task_revision,
                      h.envelope AS handoff, h.digest AS handoff_digest
               FROM proposals p JOIN handoffs h ON h.id = p.handoff_id
               JOIN tasks t ON t.id = h.task_id JOIN projects j ON j.id = t.project_id
               WHERE p.id = ? AND j.workspace_id = ?""",
            (proposal_id, self.workspace.id),
        ).fetchone()
        if row is None:
            raise ConflictError(f"Proposal not found: {proposal_id}")
        return row

    def _current_proposal(self, connection, task):
        row = connection.execute(
            """SELECT p.id FROM proposals p JOIN handoffs h ON h.id = p.handoff_id
               WHERE h.task_id = ? AND h.task_revision = ?""",
            (task["id"], task["current_revision"]),
        ).fetchone()
        return self._proposal(connection, row["id"]) if row else None

    def request(self, task_id, proposal_id=None):
        with connect(self.workspace.database) as connection, transaction(connection):
            task = self.tasks._task(connection, task_id)
            proposal = (self._current_proposal(connection, task) if proposal_id is None
                        else self._proposal(connection, proposal_id))
            if proposal is None or proposal["task_id"] != task_id:
                raise ConflictError("No matching proposal for this task.")
            existing = connection.execute(
                "SELECT envelope FROM review_requests WHERE proposal_id = ?", (proposal["id"],)
            ).fetchone()
            if existing:
                return json.loads(existing["envelope"])
            if (task["status"] != "proposed"
                    or proposal["task_revision"] != task["current_revision"]):
                raise ConflictError("Only the current proposed revision can start a review.")
            record = {
                "schema_version": 1, "kind": "review_request", "id": str(uuid4()),
                "workspace_id": self.workspace.id, "task_id": task_id, "created_at": utc_now(),
                "payload": {
                    "proposal_id": proposal["id"], "proposal_sha256": proposal["digest"],
                    "handoff": json.loads(proposal["handoff"]),
                    "proposal": json.loads(proposal["envelope"]),
                },
            }
            validate(record, "review_request")
            connection.execute(
                "INSERT INTO review_requests VALUES (?, ?, ?, ?)",
                (record["id"], proposal["id"], canonical(record).decode(), digest(record)),
            )
            connection.execute("UPDATE tasks SET status = 'in_review' WHERE id = ?", (task_id,))
            self.tasks._event(connection, task_id, task["current_revision"], "in_review", record["id"])
            return record

    def get_request(self, proposal_id):
        with connect(self.workspace.database) as connection:
            self._proposal(connection, proposal_id)
            row = connection.execute(
                "SELECT envelope FROM review_requests WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise ConflictError("No saved review request. Export a review request first.")
            return json.loads(row["envelope"])

    def export(self, task_id, path: Path | BinaryIO, proposal_id=None, *, format="json"):
        if format not in EXPORT_FORMATS:
            raise ValidationError("Unknown export format.")
        record = self.request(task_id, proposal_id)
        try:
            write_export(path, record, content=render_exchange(record, format))
        except (ConflictError, StorageError) as exc:
            raise type(exc)(f"{exc}; saved review request {record['id']} "
                            f"for proposal {record['payload']['proposal_id']}.") from exc
        return record

    def import_review(self, path: Path | BinaryIO):
        record = read_record(path, "review")
        payload = record["payload"]
        checksum = digest(record)
        with connect(self.workspace.database) as connection, transaction(connection):
            if record["workspace_id"] != self.workspace.id:
                raise ConflictError("Review belongs to another workspace.")
            task = self.tasks._task(connection, record["task_id"])
            existing = connection.execute(
                "SELECT envelope, digest FROM reviews WHERE id = ?", (record["id"],)
            ).fetchone()
            if existing:
                if existing["digest"] == checksum:
                    return json.loads(existing["envelope"])
                raise ConflictError("Review ID already exists with different content.")
            proposal = self._proposal(connection, payload["proposal_id"])
            request = connection.execute(
                "SELECT * FROM review_requests WHERE id = ? AND proposal_id = ?",
                (payload["request_id"], proposal["id"]),
            ).fetchone()
            if (request is None or proposal["task_id"] != task["id"]
                    or proposal["digest"] != payload["proposal_sha256"]):
                raise ConflictError("Review does not match a stored request and proposal digest.")
            if (proposal["task_revision"] != task["current_revision"]
                    or task["status"] not in ("in_review", "reviewed")):
                raise ConflictError("Review is outdated or the review cycle is closed.")
            snapshot = json.loads(request["envelope"])["payload"]
            author = snapshot["proposal"]["payload"]["author"]
            reviewer_key = payload["reviewer"].strip().casefold()
            if reviewer_key == author.strip().casefold():
                raise ConflictError("Reviewer must be independent of the proposal author.")
            if connection.execute(
                "SELECT 1 FROM reviews WHERE request_id = ? AND reviewer_key = ?",
                (request["id"], reviewer_key),
            ).fetchone():
                raise ConflictError("This reviewer already reviewed the proposal.")
            count = len(snapshot["handoff"]["payload"]["acceptance_criteria"])
            if {a["criterion_index"] for a in payload["assessments"]} != set(range(1, count + 1)):
                raise ValidationError("Review must assess every acceptance criterion exactly once.")
            for table in ("handoffs", "proposals", "review_requests", "decisions"):
                if connection.execute(f"SELECT 1 FROM {table} WHERE id = ?", (record["id"],)).fetchone():
                    raise ConflictError("Review ID conflicts with an existing record.")
            connection.execute(
                "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?)",
                (record["id"], request["id"], reviewer_key, canonical(record).decode(),
                 checksum, utc_now()),
            )
            connection.execute("UPDATE tasks SET status = 'reviewed' WHERE id = ?", (task["id"],))
            self.tasks._event(connection, task["id"], task["current_revision"], "reviewed", record["id"])
        return record

    def _reviews(self, connection, proposal_id):
        return [json.loads(row["envelope"]) for row in connection.execute(
            """SELECT r.envelope FROM reviews r JOIN review_requests q ON q.id = r.request_id
               WHERE q.proposal_id = ? ORDER BY r.imported_at, r.id""", (proposal_id,)
        )]

    def list(self, proposal_id):
        with connect(self.workspace.database) as connection:
            self._proposal(connection, proposal_id)
            return self._reviews(connection, proposal_id)

    def show(self, review_id):
        identifier(review_id, "review ID")
        with connect(self.workspace.database) as connection:
            row = connection.execute(
                """SELECT r.envelope, q.proposal_id FROM reviews r
                   JOIN review_requests q ON q.id = r.request_id WHERE r.id = ?""",
                (review_id,),
            ).fetchone()
            if row is None:
                raise ConflictError(f"Review not found: {review_id}")
            self._proposal(connection, row["proposal_id"])
            return json.loads(row["envelope"])

    @staticmethod
    def _comparison(proposal, reviews):
        verdicts = [review["payload"]["verdict"] for review in reviews]
        criteria = json.loads(proposal["handoff"])["payload"]["acceptance_criteria"]
        proposal_payload = json.loads(proposal["envelope"])["payload"]
        return {
            "proposal_id": proposal["id"],
            "proposal_sha256": proposal["digest"],
            "task_revision": proposal["task_revision"],
            "proposal_author": proposal_payload["author"],
            "proposal_summary": proposal_payload["summary"],
            "proposed_changes": proposal_payload["proposed_changes"],
            "proposal_checks_reported": proposal_payload["checks_reported"],
            "recommendations": [
                {"review_id": r["id"], **r["payload"]} for r in reviews
            ],
            "criteria": [
                {"index": index, "criterion": criterion, "assessments": [
                    {"review_id": r["id"], "reviewer": r["payload"]["reviewer"],
                     **a} for r in reviews for a in r["payload"]["assessments"]
                    if a["criterion_index"] == index
                ]} for index, criterion in enumerate(criteria, 1)
            ],
            "conflicting_verdicts": len(set(verdicts)) > 1,
            "recommendations_allow_approval": bool(verdicts) and all(v == "approve" for v in verdicts),
        }

    def compare(self, proposal_id):
        with connect(self.workspace.database) as connection, transaction(connection):
            proposal = self._proposal(connection, proposal_id)
            task = self.tasks._task(connection, proposal["task_id"])
            result = self._comparison(proposal, self._reviews(connection, proposal_id))
            result["is_current_revision"] = proposal["task_revision"] == task["current_revision"]
            result["task_status"] = task["status"]
            result["approval_eligible"] = (
                result["is_current_revision"] and task["status"] == "reviewed"
                and result["recommendations_allow_approval"]
            )
            return result

    def _target(self, connection, task_id):
        task = self.tasks._task(connection, task_id)
        proposal = self._current_proposal(connection, task)
        comparison = None if proposal is None else self._comparison(
            proposal, self._reviews(connection, proposal["id"])
        )
        return {
            "task_id": task_id, "task_revision": task["current_revision"], "status": task["status"],
            "title": self.tasks._revision(connection, task_id, task["current_revision"])["title"],
            "proposal": comparison,
        }

    def decision_target(self, task_id):
        with connect(self.workspace.database) as connection, transaction(connection):
            return self._target(connection, task_id)

    def decide(self, target, outcome, human_label, explanation=None):
        """Record a local human decision only if the preview is still current."""
        if outcome not in ("approved", "rejected", "changes_requested"):
            raise ValidationError("Invalid human decision outcome.")
        human_label = label(human_label, "human label")
        if explanation is not None:
            text(explanation, "decision explanation", required=True)
        task_id = target["task_id"]
        with connect(self.workspace.database) as connection, transaction(connection):
            current = self._target(connection, task_id)
            if current != target:
                raise ConflictError("Task, proposal, or reviews changed since the decision preview.")
            status = current["status"]
            if status in ("approved", "rejected"):
                raise ConflictError("Task already has a terminal human decision.")
            comparison = current["proposal"]
            if outcome != "rejected" and status != "reviewed":
                raise ConflictError("Approval or a revision request requires a reviewed proposal.")
            if outcome == "approved" and not comparison["recommendations_allow_approval"]:
                raise ConflictError("Approval requires an approving review and no negative recommendations.")
            record = {
                "id": str(uuid4()), "task_id": task_id, "task_revision": current["task_revision"],
                "proposal_id": comparison["proposal_id"] if comparison else None,
                "proposal_digest": comparison["proposal_sha256"] if comparison else None,
                "human_label": human_label, "outcome": outcome, "explanation": explanation,
                "review_ids": [r["review_id"] for r in comparison["recommendations"]] if comparison else [],
                "created_at": utc_now(),
            }
            connection.execute(
                """INSERT INTO decisions (id, task_id, task_revision, proposal_id, proposal_digest,
                   human_label, outcome, explanation, review_ids, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (record["id"], task_id, record["task_revision"], record["proposal_id"],
                 record["proposal_digest"], human_label, outcome, explanation,
                 json.dumps(record["review_ids"]), record["created_at"]),
            )
            connection.execute("UPDATE tasks SET status = ? WHERE id = ?", (outcome, task_id))
            self.tasks._event(connection, task_id, record["task_revision"], outcome, record["id"])
            return record

    def decisions(self, task_id):
        with connect(self.workspace.database) as connection:
            self.tasks._task(connection, task_id)
            records = [dict(row) for row in connection.execute(
                "SELECT * FROM decisions WHERE task_id = ? ORDER BY created_at, id", (task_id,)
            )]
            for record in records:
                record["review_ids"] = json.loads(record["review_ids"])
            return records
