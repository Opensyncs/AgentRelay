"""Validated SQLite snapshots and non-overwriting workspace restoration."""

from contextlib import closing, contextmanager
from dataclasses import fields
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic
from uuid import uuid4

from .dependencies import validate_dependency_history
from .errors import ConflictError, StorageError, ValidationError
from .interchange import canonical, digest, identifier, label, text, validate, validate_timestamp
from .storage import APPLICATION_ID, MIGRATION_TABLE, MIGRATIONS, SCHEMA_VERSION, connect, migrate
from .tasks import TaskRevision
from .workspace import DATABASE, DIRECTORY, Workspace, _marker_exists, _root, validate_name


def _schema(connection):
    # SQL from earlier versions used different indentation; normalize whitespace.
    return [
        (kind, name, table, " ".join(sql.split()))
        for kind, name, table, sql in connection.execute(
            """SELECT type, name, tbl_name, sql FROM sqlite_master
               WHERE sql IS NOT NULL ORDER BY type, name"""
        )
    ]


def _expected_schema(version):
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(MIGRATION_TABLE)
        for migration in MIGRATIONS[:version]:
            for statement in migration:
                connection.execute(statement)
        return _schema(connection)


def _stored_record(row, kind, workspace_id):
    record = validate(json.loads(row["envelope"]), kind)
    if (record["id"] != row["id"] or record["workspace_id"] != workspace_id
            or canonical(record).decode("utf-8") != row["envelope"] or digest(record) != row["digest"]):
        raise ValidationError(f"Stored {kind} does not match its identity or digest.")
    return record


def _validate_bindings(connection, workspace_id, version):
    if version < 2:
        return
    previous_proposal = {}
    for row in connection.execute(
        """SELECT r.*, t.project_id, h.id, h.envelope, h.digest, p.id AS proposal_id
           FROM task_revisions r JOIN tasks t ON t.id = r.task_id
           LEFT JOIN handoffs h ON h.task_id = r.task_id AND h.task_revision = r.revision
           LEFT JOIN proposals p ON p.handoff_id = h.id
           ORDER BY r.task_id, r.revision"""
    ):
        revision = TaskRevision(
            row["title"], row["description"], json.loads(row["requirements"]),
            json.loads(row["acceptance_criteria"]), row["priority"], row["assignee"],
        ).validated()
        validate_timestamp(row["created_at"])
        if row["change_rationale"] is not None:
            text(row["change_rationale"], "change rationale", required=True)
        if row["envelope"] is None:
            continue
        record = _stored_record(row, "task_handoff", workspace_id)
        payload = record["payload"]
        if (record["task_id"] != row["task_id"]
                or payload["task_revision"] != row["revision"]
                or payload["project_id"] != row["project_id"]):
            raise ValidationError("Stored handoff does not match its task revision.")
        if (any(payload[field.name] != getattr(revision, field.name) for field in fields(TaskRevision))
                or payload["change_rationale"] != row["change_rationale"]):
            raise ValidationError("Stored task revision differs from its frozen handoff.")
        if payload["previous_proposal_id"] != previous_proposal.get(row["task_id"]):
            raise ValidationError("Stored handoff does not reference the correct previous proposal.")
        if row["proposal_id"] is not None:
            previous_proposal[row["task_id"]] = row["proposal_id"]
    for row in connection.execute(
        """SELECT p.*, h.task_id, h.digest AS handoff_digest
           FROM proposals p JOIN handoffs h ON h.id = p.handoff_id"""
    ):
        record = _stored_record(row, "proposal", workspace_id)
        if (record["task_id"] != row["task_id"] or record["payload"]["handoff_id"] != row["handoff_id"]
                or record["payload"]["handoff_sha256"] != row["handoff_digest"]):
            raise ValidationError("Stored proposal does not match its handoff.")
    if version < 3:
        return
    for row in connection.execute(
        """SELECT q.*, p.digest AS proposal_digest, h.task_id, h.digest AS handoff_digest
           FROM review_requests q JOIN proposals p ON p.id = q.proposal_id
           JOIN handoffs h ON h.id = p.handoff_id"""
    ):
        record = _stored_record(row, "review_request", workspace_id)
        payload = record["payload"]
        if (record["task_id"] != row["task_id"] or payload["proposal_id"] != row["proposal_id"]
                or payload["proposal_sha256"] != row["proposal_digest"]
                or digest(payload["handoff"]) != row["handoff_digest"]):
            raise ValidationError("Stored review request does not match its proposal.")
    for row in connection.execute(
        """SELECT r.*, q.proposal_id, p.digest AS proposal_digest, h.task_id,
                  q.envelope AS request_envelope
           FROM reviews r JOIN review_requests q ON q.id = r.request_id
           JOIN proposals p ON p.id = q.proposal_id JOIN handoffs h ON h.id = p.handoff_id"""
    ):
        record = _stored_record(row, "review", workspace_id)
        payload = record["payload"]
        snapshot = json.loads(row["request_envelope"])["payload"]
        count = len(snapshot["handoff"]["payload"]["acceptance_criteria"])
        if (record["task_id"] != row["task_id"] or payload["request_id"] != row["request_id"]
                or payload["proposal_id"] != row["proposal_id"]
                or payload["proposal_sha256"] != row["proposal_digest"]
                or payload["reviewer"].casefold() != row["reviewer_key"]
                or row["reviewer_key"] == snapshot["proposal"]["payload"]["author"].casefold()
                or {a["criterion_index"] for a in payload["assessments"]} != set(range(1, count + 1))):
            raise ValidationError("Stored review does not match its request or criteria.")
    _validate_decisions(connection)
    _validate_task_states(connection)
    if version >= 4:
        validate_dependency_history(connection)


def _validate_decisions(connection):
    for row in connection.execute(
        """SELECT d.*, p.digest AS stored_digest, h.task_id AS proposal_task,
                  h.task_revision AS proposal_revision, expected_p.id AS expected_proposal
           FROM decisions d LEFT JOIN proposals p ON p.id = d.proposal_id
           LEFT JOIN handoffs h ON h.id = p.handoff_id
           LEFT JOIN handoffs expected_h ON expected_h.task_id = d.task_id
               AND expected_h.task_revision = d.task_revision
           LEFT JOIN proposals expected_p ON expected_p.handoff_id = expected_h.id"""
    ):
        identifier(row["id"], "decision ID")
        label(row["human_label"], "human label")
        validate_timestamp(row["created_at"])
        if row["explanation"] is not None:
            text(row["explanation"], "decision explanation", required=True)
        ids = json.loads(row["review_ids"])
        if not isinstance(ids, list):
            raise ValidationError("Stored decision review IDs must be an array.")
        for review_id in ids:
            identifier(review_id, "decision review ID")
        reviews = {r["id"]: json.loads(r["envelope"])["payload"]["verdict"]
                   for r in connection.execute(
                       """SELECT r.id, r.envelope FROM reviews r
                          JOIN review_requests q ON q.id = r.request_id WHERE q.proposal_id = ?""",
                       (row["proposal_id"],),
                   )}
        if len(ids) != len(set(ids)) or set(ids) != reviews.keys():
            raise ValidationError("Stored decision does not match its review set.")
        if row["proposal_id"] != row["expected_proposal"] or (row["proposal_id"] is not None and (
            row["task_id"] != row["proposal_task"] or row["task_revision"] != row["proposal_revision"]
            or row["proposal_digest"] != row["stored_digest"]
        )):
            raise ValidationError("Stored decision does not match its proposal revision.")
        if row["outcome"] != "rejected" and (row["proposal_id"] is None or not reviews):
            raise ValidationError("Stored approval or change request is missing its reviews.")
        if row["outcome"] == "approved" and any(v != "approve" for v in reviews.values()):
            raise ValidationError("Stored approval has conflicting recommendations.")


def _validate_task_states(connection):
    for row in connection.execute(
        """SELECT t.id, t.current_revision, t.status, h.id AS handoff_id,
                  p.id AS proposal_id, q.id AS request_id,
                  (SELECT COUNT(*) FROM reviews r WHERE r.request_id = q.id) AS review_count
           FROM tasks t LEFT JOIN handoffs h
               ON h.task_id = t.id AND h.task_revision = t.current_revision
           LEFT JOIN proposals p ON p.handoff_id = h.id
           LEFT JOIN review_requests q ON q.proposal_id = p.id"""
    ):
        decisions = [d[0] for d in connection.execute(
            "SELECT outcome FROM decisions WHERE task_id = ? AND task_revision = ?",
            (row["id"], row["current_revision"]),
        )]
        status = row["status"]
        if status in ("approved", "changes_requested", "rejected"):
            permitted = ([status], ["changes_requested", "rejected"]) if status == "rejected" else ([status],)
            if sorted(decisions) not in permitted:
                raise ValidationError("Stored terminal or change-request status is missing its human decision.")
            continue
        expected = ("reviewed" if row["review_count"] else
                    "in_review" if row["request_id"] else
                    "proposed" if row["proposal_id"] else
                    "handed_off" if row["handoff_id"] else "draft")
        if decisions or status != expected:
            raise ValidationError("Stored task status does not match its current records.")


def _validate_database(connection):
    """Check identity, known schema, SQLite integrity and immutable record hashes."""
    connection.execute("PRAGMA trusted_schema = OFF")
    if connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise StorageError("Backup is not an AgentRelay database.")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if not 1 <= version <= SCHEMA_VERSION:
        raise StorageError(f"Unsupported backup schema {version}; supported versions are 1–{SCHEMA_VERSION}.")
    if _schema(connection) != _expected_schema(version):
        raise StorageError("Backup schema contains missing, modified, or unexpected objects.")
    if [row[0] for row in connection.execute("PRAGMA integrity_check")] != ["ok"]:
        raise StorageError("Backup database integrity check failed.")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise StorageError("Backup contains invalid foreign key references.")
    versions = [row[0] for row in connection.execute(
        "SELECT version FROM schema_migrations ORDER BY version"
    )]
    if versions != list(range(1, version + 1)):
        raise StorageError("Backup migration history is inconsistent.")
    rows = connection.execute("SELECT id, name, created_at FROM workspace").fetchall()
    if len(rows) != 1:
        raise StorageError("Backup must contain exactly one workspace.")
    metadata = tuple(rows[0])
    try:
        identifier(metadata[0], "workspace ID")
        validate_timestamp(metadata[2])
        if validate_name(metadata[1]) != metadata[1]:
            raise ValidationError("Workspace name is not normalized.")
        _validate_bindings(connection, metadata[0], version)
    except (ValidationError, ValueError, TypeError, RecursionError) as exc:
        raise StorageError(f"Backup record validation failed: {exc}") from exc
    return metadata


@contextmanager
def _staged_snapshot(source: Path, directory: Path):
    """Use SQLite's online backup API; the source is opened read-only."""
    temporary = None
    try:
        if not source.is_file():
            raise ValidationError("Backup source must be an existing regular database file.")
        with NamedTemporaryFile(dir=directory, prefix=".agentrelay-snapshot-", delete=False) as stream:
            temporary = Path(stream.name)
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=5, isolation_level=None)) as origin:
            origin.execute("PRAGMA trusted_schema = OFF")
            with connect(temporary) as destination:
                deadline = monotonic() + 30

                def progress(status, remaining, total):
                    if monotonic() > deadline:
                        raise StorageError("SQLite snapshot timed out; retry when the workspace is idle.")

                origin.backup(destination, pages=128, progress=progress, sleep=0.05)
        yield temporary
    except sqlite3.Error as exc:
        raise StorageError(f"Cannot read SQLite backup: {exc}") from exc
    except OSError as exc:
        raise StorageError(f"Cannot stage SQLite backup: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _publish(source, destination):
    try:
        os.link(source, destination)
    except FileExistsError as exc:
        raise ConflictError(f"Destination already exists: {destination}") from exc
    except OSError as exc:
        raise StorageError(f"Cannot publish database snapshot: {exc}") from exc


def _backup_database(source, destination, workspace_id, *, expected_version=None):
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ConflictError(f"Backup destination already exists: {destination}")
    with _staged_snapshot(source, destination.parent) as staged:
        with connect(staged) as connection:
            metadata = _validate_database(connection)
            if metadata[0] != workspace_id:
                raise StorageError("Workspace identity changed during backup.")
            if (expected_version is not None
                    and connection.execute("PRAGMA user_version").fetchone()[0] != expected_version):
                raise StorageError("Workspace schema changed during pre-upgrade backup.")
        _publish(staged, destination)
    return destination


def backup_workspace(workspace: Workspace, destination: Path):
    return _backup_database(workspace.database, destination, workspace.id)


def preserve_pre_upgrade(connection, version):
    """Snapshot committed original data while the migration holds its write lock."""
    source = next(row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main")
    if not source:
        raise StorageError("A live upgrade requires an on-disk recovery snapshot.")
    source = Path(source)
    rows = connection.execute("SELECT id FROM workspace").fetchall()
    if len(rows) != 1:
        raise StorageError("Workspace metadata is missing or invalid.")
    destination = source.parent / f"pre-upgrade-schema-{version}-{uuid4()}.sqlite3"
    # The separate read-only origin sees committed state before DDL. BEGIN
    # IMMEDIATE on the migration connection excludes other writers throughout.
    return _backup_database(source, destination, rows[0][0], expected_version=version)


def restore_workspace(root: Path, source: Path):
    root = _root(root)
    marker = root / DIRECTORY
    if any(_marker_exists(parent) for parent in (root, *root.parents)):
        raise ConflictError("A workspace already exists at this location or an ancestor. "
                            "Restore into a separate existing directory.")
    with _staged_snapshot(source, root) as staged:
        with connect(staged) as connection:
            metadata = _validate_database(connection)
            migrate(connection, staged_restore=True)
            _validate_database(connection)
        try:
            marker.mkdir()
        except FileExistsError as exc:
            raise ConflictError(f"Workspace already exists: {marker}") from exc
        except OSError as exc:
            raise StorageError(f"Cannot create restored workspace: {exc}") from exc
        try:
            _publish(staged, marker / DATABASE)
        except (StorageError, ConflictError):
            # Remove only the empty directory created by this call, if still empty.
            try:
                marker.rmdir()
            except OSError:
                pass
            raise
    return Workspace(root, *metadata)
