"""Workspace-local CLI identifiers; never change persisted or interchange IDs."""

from bisect import bisect_left
import re

from .errors import ConflictError, ValidationError
from .storage import connect

TABLES = {
    "project": ("projects", 1),
    "task": ("tasks", 2),
    "memory": ("memory_entries", 2),
    "handoff": ("handoffs", 2),
    "proposal": ("proposals", 2),
    "review_request": ("review_requests", 3),
    "review": ("reviews", 3),
    "decision": ("decisions", 3),
}


def _read_ids(connection, kind):
    table, introduced = TABLES[kind]  # Only internal, allow-listed record types.
    if connection.execute("PRAGMA user_version").fetchone()[0] < introduced:
        # This record type does not yet exist in the legacy schema.
        return []
    return [row[0] for row in connection.execute(f"SELECT id FROM {table} ORDER BY id")]


class Identifiers:
    def __init__(self, workspace=None, *, connection=None):
        self.workspace = workspace
        self._connection = connection
        self._ids = {}

    def _load(self, kind):
        if kind not in self._ids:
            if self._connection is not None:
                ids = _read_ids(self._connection, kind)
            else:
                with connect(self.workspace.database) as connection:
                    ids = _read_ids(connection, kind)
            self._ids[kind] = ([value.replace("-", "") for value in ids], ids)
        return self._ids[kind]

    def resolve(self, kind, value):
        # Leave full UUID syntax and validation to the existing repositories.
        # Compact prefixes can extend across the UUID's usual hyphen positions.
        if not re.fullmatch(r"[0-9a-fA-F]{6,32}", value):
            if re.fullmatch(r"[0-9a-fA-F]{1,5}", value):
                raise ValidationError(f"{kind} ID prefix must contain at least six hexadecimal digits.")
            return value
        prefix = value.lower()
        compact, ids = self._load(kind)
        start = bisect_left(compact, prefix)
        end = bisect_left(compact, prefix + "g")
        if start == end:
            raise ConflictError(f"No {kind} matches ID prefix {prefix}.")
        if end - start > 1:
            candidates = ", ".join(ids[start:min(end, start + 10)])
            remaining = f" (and {end - start - 10} more)" if end - start > 10 else ""
            raise ConflictError(f"Ambiguous {kind} ID prefix {prefix}: {candidates}{remaining}. "
                                "Use a longer prefix or full UUID.")
        return ids[start]

    def short(self, kind, value):
        compact, ids = self._load(kind)
        target = value.replace("-", "")
        index = bisect_left(compact, target)
        if index == len(ids) or ids[index] != value:
            return value
        for length in range(8, 33):
            prefix = target[:length]
            if ((index == 0 or not compact[index - 1].startswith(prefix))
                    and (index + 1 == len(ids) or not compact[index + 1].startswith(prefix))):
                return prefix
        return value
