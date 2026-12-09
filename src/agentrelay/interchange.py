"""Version 1 of the provider-independent interchange contract."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import UUID

from .errors import ConflictError, StorageError, ValidationError

MAX_FILE = 2 * 1024 * 1024
MAX_TEXT = 256 * 1024
MAX_ITEMS = 256
PRIORITIES = ("low", "normal", "high", "urgent")
VERDICTS = ("approve", "changes_requested", "reject")
SEVERITIES = ("info", "low", "medium", "high", "critical")
ASSESSMENTS = ("met", "not_met", "uncertain")


def text(value, field, *, required=False, limit=MAX_TEXT):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValidationError(f"{field} must be valid UTF-8.") from exc
    if size > limit or "\x00" in value or (required and not value.strip()):
        raise ValidationError(f"Invalid {field}: empty, oversized, or contains NUL.")
    return value


def strings(value, field, *, required=False):
    if not isinstance(value, (list, tuple)) or len(value) > MAX_ITEMS:
        raise ValidationError(f"{field} must be an array of at most {MAX_ITEMS} strings.")
    if required and not value:
        raise ValidationError(f"{field} must contain at least one item.")
    return [text(item, field, required=True) for item in value]


def identifier(value, field):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise ValidationError(f"{field} must be a canonical UUID.") from exc
    return value


def label(value, field):
    text(value, field, required=True)
    if len(value) > 128 or not value.isprintable() or value != value.strip():
        raise ValidationError(f"{field} must be 1–128 printable, trimmed characters.")
    return value


def _fields(value, expected):
    if not isinstance(value, dict) or value.keys() != set(expected.split()):
        raise ValidationError(f"Expected exactly these fields: {expected}.")


def validate_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z",
        value,
    ):
        raise ValidationError(
            "created_at must be an RFC 3339 UTC timestamp ending in Z, "
            "with optional fractional-second digits."
        )
    try:
        # Validate the calendar and clock independently of fractional precision.
        # The original string remains part of the immutable, hashed envelope.
        datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError as exc:
        raise ValidationError("Invalid created_at timestamp.") from exc


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValidationError("Expected a lowercase SHA-256 digest.")


def canonical(record):
    return json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(record):
    return hashlib.sha256(canonical(record)).hexdigest()


def validate(record, kind):
    _fields(record, "schema_version kind id workspace_id task_id created_at payload")
    if type(record["schema_version"]) is not int or record["schema_version"] != 1:
        raise ValidationError("Unsupported interchange schema version.")
    if kind not in ("task_handoff", "proposal", "review_request", "review") or record["kind"] != kind:
        raise ValidationError(f"Expected a {kind} record.")
    for field in ("id", "workspace_id", "task_id"):
        identifier(record[field], field)
    validate_timestamp(record["created_at"])
    payload = record["payload"]
    if kind == "proposal":
        _fields(payload, "handoff_id handoff_sha256 author summary proposed_changes "
                         "checks_reported open_questions")
        identifier(payload["handoff_id"], "handoff_id")
        _digest(payload["handoff_sha256"])
        label(payload["author"], "author")
        text(payload["summary"], "summary", required=True)
        text(payload["proposed_changes"], "proposed_changes", required=True)
        strings(payload["checks_reported"], "checks_reported")
        strings(payload["open_questions"], "open_questions")
    elif kind == "task_handoff":
        _fields(payload, "project_id task_revision title description requirements "
                         "acceptance_criteria priority assignee context previous_proposal_id "
                         "change_rationale")
        identifier(payload["project_id"], "project_id")
        if type(payload["task_revision"]) is not int or payload["task_revision"] < 1:
            raise ValidationError("Invalid task revision.")
        label(payload["title"], "title")
        text(payload["description"], "description")
        strings(payload["requirements"], "requirements")
        strings(payload["acceptance_criteria"], "acceptance_criteria", required=True)
        if payload["priority"] not in PRIORITIES:
            raise ValidationError("Invalid priority.")
        if payload["assignee"] is not None:
            label(payload["assignee"], "assignee")
        context = payload["context"]
        if not isinstance(context, list) or len(context) > MAX_ITEMS:
            raise ValidationError("Invalid context array.")
        entries = set()
        for entry in context:
            _fields(entry, "entry_id revision title body")
            entry_id = identifier(entry["entry_id"], "memory entry ID")
            if entry_id in entries or type(entry["revision"]) is not int or entry["revision"] < 1:
                raise ValidationError("Invalid or duplicate memory revision.")
            entries.add(entry_id)
            label(entry["title"], "memory title")
            text(entry["body"], "memory body", required=True)
        if payload["previous_proposal_id"] is not None:
            identifier(payload["previous_proposal_id"], "previous_proposal_id")
        if payload["change_rationale"] is not None:
            text(payload["change_rationale"], "change_rationale")
    elif kind == "review_request":
        _fields(payload, "proposal_id proposal_sha256 handoff proposal")
        identifier(payload["proposal_id"], "proposal_id")
        _digest(payload["proposal_sha256"])
        handoff = validate(payload["handoff"], "task_handoff")
        proposal = validate(payload["proposal"], "proposal")
        if any(nested[field] != record[field] for nested in (handoff, proposal)
               for field in ("workspace_id", "task_id")):
            raise ValidationError("Review request snapshots have inconsistent identities.")
        if (proposal["id"] != payload["proposal_id"]
                or digest(proposal) != payload["proposal_sha256"]
                or proposal["payload"]["handoff_id"] != handoff["id"]
                or proposal["payload"]["handoff_sha256"] != digest(handoff)):
            raise ValidationError("Review request snapshots do not match their digests.")
    else:
        _validate_review(payload)
    if len(canonical(record)) > MAX_FILE:
        raise ValidationError("Record exceeds 2 MiB.")
    return record


def _validate_review(payload):
    _fields(payload, "request_id proposal_id proposal_sha256 reviewer verdict summary "
                     "findings assessments checks_reported")
    identifier(payload["request_id"], "request_id")
    identifier(payload["proposal_id"], "proposal_id")
    _digest(payload["proposal_sha256"])
    label(payload["reviewer"], "reviewer")
    if payload["verdict"] not in VERDICTS:
        raise ValidationError("Invalid review verdict.")
    text(payload["summary"], "summary", required=True)
    strings(payload["checks_reported"], "checks_reported")
    findings = payload["findings"]
    if not isinstance(findings, list) or len(findings) > MAX_ITEMS:
        raise ValidationError("Invalid findings array.")
    for finding in findings:
        _fields(finding, "severity description recommendation")
        if finding["severity"] not in SEVERITIES:
            raise ValidationError("Invalid finding severity.")
        text(finding["description"], "finding description", required=True)
        text(finding["recommendation"], "finding recommendation", required=True)
    assessments = payload["assessments"]
    if not isinstance(assessments, list) or not 1 <= len(assessments) <= MAX_ITEMS:
        raise ValidationError("Invalid acceptance-criteria assessments array.")
    indices = set()
    for assessment in assessments:
        _fields(assessment, "criterion_index status explanation")
        index = assessment["criterion_index"]
        if type(index) is not int or not 1 <= index <= MAX_ITEMS or index in indices:
            raise ValidationError("Invalid or duplicate criterion index.")
        indices.add(index)
        if assessment["status"] not in ASSESSMENTS:
            raise ValidationError("Invalid criterion assessment status.")
        text(assessment["explanation"], "assessment explanation", required=True)
    if payload["verdict"] == "approve" and (
        any(f["severity"] in ("high", "critical") for f in findings)
        or any(a["status"] != "met" for a in assessments)
    ):
        raise ValidationError("An approving review requires all criteria met and no high or critical findings.")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValidationError("Non-finite JSON numbers are not supported.")


def _check_depth(value, depth=0):
    if depth > 16:
        raise ValidationError("JSON nesting exceeds 16 levels.")
    if isinstance(value, dict):
        for child in value.values():
            _check_depth(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_depth(child, depth + 1)


def _read_stream(stream, limit):
    data = bytearray()
    while len(data) <= limit:
        chunk = stream.read(min(65536, limit + 1 - len(data)))
        if not isinstance(chunk, bytes):
            raise ValidationError("Input requires a blocking binary stream.")
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


def _read_bounded(source: Path | BinaryIO, field, limit):
    try:
        if isinstance(source, Path):
            if not source.is_file():
                raise ValidationError("Input requires a regular file.")
            # Recheck the opened descriptor and avoid blocking on a replaced file.
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(source, flags), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValidationError("Input requires a regular file.")
                data = _read_stream(stream, limit)
        else:
            data = _read_stream(source, limit)
    except KeyboardInterrupt as exc:
        raise StorageError(f"Reading {field} was interrupted.") from exc
    except (OSError, ValueError) as exc:
        raise StorageError(f"Cannot read {field}: {exc}") from exc
    if len(data) > limit:
        raise ValidationError(f"{field} input exceeds {limit} bytes.")
    return data


def read_text(source: Path | BinaryIO, field, *, required=False):
    data = _read_bounded(source, field, MAX_TEXT)
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"{field} must be valid UTF-8.") from exc
    return text(value, field, required=required)


def read_json(source: Path | BinaryIO, field):
    data = _read_bounded(source, field, MAX_FILE)
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                            parse_constant=_reject_constant)
        _check_depth(record)
    except (ValueError, RecursionError) as exc:
        raise ValidationError(f"Invalid UTF-8 JSON {field}.") from exc
    return record


def read_record(source: Path | BinaryIO, kind):
    return validate(read_json(source, kind), kind)


def read_proposal(source: Path | BinaryIO):
    return read_record(source, "proposal")


def write_export(path: Path | BinaryIO, record, *, content=None):
    """Publish a complete file without replacement, or write document bytes to a stream."""
    data = canonical(record) if content is None else content
    if not isinstance(path, Path):
        try:
            remaining = memoryview(data)
            while remaining:
                count = path.write(remaining)
                if not isinstance(count, int) or not 0 < count <= len(remaining):
                    raise OSError("Incomplete stream write.")
                remaining = remaining[count:]
            path.flush()
        except KeyboardInterrupt as exc:
            raise StorageError("Export stream was interrupted.") from exc
        except (OSError, ValueError) as exc:
            raise StorageError(f"Cannot export to stream: {exc}") from exc
        return
    path = path.absolute()
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    except FileExistsError as exc:
        raise ConflictError(f"Export destination already exists: {path}") from exc
    except OSError as exc:
        raise StorageError(f"Cannot export record: {exc}") from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                raise StorageError(f"Cannot remove temporary export file: {exc}") from exc
