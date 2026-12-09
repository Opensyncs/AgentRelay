"""Measure a controlled five-task v0.1/rc1 CLI workflow using fictional input."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4


def database_rows(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )]
        return {name: sorted(connection.execute(f'SELECT * FROM "{name}"').fetchall(), key=repr)
                for name in tables}


class Run:
    def __init__(self, source, workspace, candidate):
        self.env = dict(os.environ, PYTHONPATH=str(source), PYTHONIOENCODING="utf-8")
        self.workspace = workspace
        self.candidate = candidate
        self.metrics = dict(commands=0, expected_rejections=0, full_uuid_arguments=0,
                            short_id_arguments=0, generated_documents=0,
                            exchange_file_writes=0, timestamp_corrections=0)

    def cli(self, *args, code=0, input_text=None, cwd=None, env=None):
        args = list(map(str, args))
        self.metrics["commands"] += 1
        self.metrics["expected_rejections"] += int(code != 0)
        self.metrics["full_uuid_arguments"] += sum(bool(re.fullmatch(r"[0-9a-f-]{36}", arg)) for arg in args)
        self.metrics["short_id_arguments"] += sum(bool(re.fullmatch(r"[0-9a-f]{8}", arg)) for arg in args)
        command = [sys.executable, "-m", "agentrelay", *args]
        print("COMMAND", json.dumps(command), "cwd", cwd or self.workspace, flush=True)
        result = subprocess.run(command, cwd=cwd or self.workspace, env=env or self.env,
                                input=input_text, capture_output=True, encoding="utf-8", timeout=30)
        print("EXIT", result.returncode, "\nSTDOUT\n" + result.stdout + "\nSTDERR\n" + result.stderr, flush=True)
        assert result.returncode == code, args
        return result.stdout

    def record(self, *args, **kwargs):
        return json.loads(self.cli(*args, **kwargs))

    def ref(self, value):
        return value[:8] if self.candidate else value

    def write(self, path, content):
        self.metrics["exchange_file_writes"] += 1
        target = self.workspace / path
        target.write_bytes(content.encode("utf-8"))
        return target

    def import_record(self, kind, record, name, *, code=0):
        payload = json.dumps(record, ensure_ascii=True)
        if self.candidate:
            return self.cli(kind, "import", "-", input_text=payload, code=code)
        path = self.write(name, payload)
        return self.cli(kind, "import", path, code=code)

    def proposal(self, task, number, revision):
        result = self.record("proposal", "template", self.ref(task))
        result["id"] = str(uuid4())
        result["created_at"] = "2026-01-01T00:00:00Z"
        result["payload"].update(author="fixture-author", summary="Fictional design",
                                 proposed_changes="Describe how the criteria would be met.")
        self.metrics["generated_documents"] += 1
        self.import_record("proposal", result, f"proposal-{number}-{revision}.json")
        return result

    def review(self, proposal, number, revision, verdict, *, precision_probe=False):
        record = self.record("review", "template", self.ref(proposal["id"]))
        record["id"] = str(uuid4())
        record["created_at"] = ("2026-01-01T00:00:00.1234567Z" if precision_probe
                                else "2026-01-01T00:00:00Z")
        record["payload"].update(reviewer=f"fixture-{verdict}", verdict=verdict,
                                 summary="Fictional document-level evaluation")
        for criterion in record["payload"]["assessments"]:
            criterion.update(status="met" if verdict == "approve" else "uncertain",
                             explanation="Fixture assessment only; no proposed code executed.")
        self.metrics["generated_documents"] += 1
        name = f"review-{number}-{revision}-{verdict}.json"
        if precision_probe and not self.candidate:
            self.import_record("review", record, name, code=2)
            record["created_at"] = "2026-01-01T00:00:00.123456Z"
            self.metrics["timestamp_corrections"] += 1
        self.import_record("review", record, name)

    def complete(self, task, number, selected_memory):
        revisions = 2 if number == 1 else 1
        for revision in range(1, revisions + 1):
            filename = f"handoff-{number}-{revision}.json"
            self.cli("handoff", "export", self.ref(task), "--out", filename,
                     "--memory", self.ref(selected_memory))
            handoff = json.loads((self.workspace / filename).read_bytes())
            assert [item["entry_id"] for item in handoff["payload"]["context"]] == [selected_memory]
            proposal = self.proposal(task, number, revision)
            self.cli("review", "export", self.ref(task), "--out", f"request-{number}-{revision}.json")
            self.review(proposal, number, revision, "approve", precision_probe=number == revision == 1)
            conflict = number == revision == 1
            if conflict:
                self.review(proposal, number, revision, "changes_requested")
            comparison = self.record("review", "compare", self.ref(proposal["id"]))
            assert comparison["conflicting_verdicts"] == conflict
            if conflict:
                self.cli("decision", "approve", self.ref(task), "--proposal", self.ref(proposal["id"]),
                         "--human", "fixture-human", input_text="APPROVE\n", code=3)
                self.cli("decision", "request-changes", self.ref(task), "--proposal", self.ref(proposal["id"]),
                         "--human", "fixture-human", "--explanation", "Clarify scope",
                         input_text="REQUEST-CHANGES\n")
                self.cli("task", "update", self.ref(task), "--reason", "Clarify scope", "--priority", "high")
            else:
                self.cli("decision", "approve", self.ref(task), "--proposal", self.ref(proposal["id"]),
                         "--human", "fixture-human", input_text="APPROVE\n")
        assert self.record("task", "show", self.ref(task))["task"]["status"] == "approved"

    def workflow(self, root):
        start = perf_counter()
        self.cli("--version")
        self.cli("init", "--name", "Fictional reading list")
        if self.candidate:
            project = self.cli("project", "create", "--name", "Reading list", "--format", "id").strip()
        else:
            project = self.cli("project", "create", "--name", "Reading list").splitlines()[0].removeprefix("ID: ")
        body = "# Style\n\nPreserve existing output.\n" * 40
        if self.candidate:
            path = self.write("context.md", body)
            memory_args = ["--body-file", path]
        else:
            memory_args = ["--body", body]
        selected = self.record("memory", "add", "--project", self.ref(project), "--title", "Style",
                               *memory_args)["id"]
        self.record("memory", "add", "--project", self.ref(project), "--title", "Unselected",
                    "--body", "Private fixture excluded from handoffs.")
        tasks = []
        for title in ("Architecture", "Data model", "Listing behavior", "Regression checks", "Documentation"):
            dependency = ["--depends-on", self.ref(tasks[-1])] if self.candidate and tasks else []
            if self.candidate:
                task = self.cli("task", "create", "--project", self.ref(project), "--title", title,
                                "--criterion", "Record the agreed result.", *dependency, "--format", "id").strip()
            else:
                task = self.record("task", "create", "--project", project, "--title", title,
                                   "--criterion", "Record the agreed result.")["task"]["id"]
            tasks.append(task)
        if self.candidate:
            assert self.record("task", "show", self.ref(tasks[1]))["blocked"]
            self.cli("handoff", "export", self.ref(tasks[1]), "--out", "blocked.json", code=3)
            assert not (self.workspace / "blocked.json").exists()
        for number, task in enumerate(tasks, 1):
            self.complete(task, number, selected)
        assert self.record("dashboard", "--format", "json")["status_counts"]["approved"] == 5
        self.metrics["coordinated_tasks"] = 5
        self.metrics["long_document_arguments"] = int(not self.candidate)
        self.metrics["core_workflow_seconds"] = round(perf_counter() - start, 3)
        self.metrics["core_workflow_commands"] = self.metrics["commands"]

        artifact_start = perf_counter()
        paths = ["handoff-1-1.json", "handoff-1-2.json", "handoff-5-1.json"]
        bundle = root / ("candidate-bundle" if self.candidate else "baseline-bundle")
        if self.candidate:
            self.cli("artifact", "export", "--root", self.workspace,
                     *[item for path in paths for item in ("--file", path)], "--out", bundle)
            self.cli("artifact", "verify", bundle)
        else:
            bundle.mkdir()
            entries = []
            for path in sorted(paths):
                data = (self.workspace / path).read_bytes()
                (bundle / path).write_bytes(data)
                entries.append({"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            (bundle / "manifest.json").write_text(json.dumps(entries), encoding="utf-8")
            assert all(hashlib.sha256((bundle / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]
                       for entry in entries)
            print("EXTERNAL baseline copy/hash/verify procedure executed for", len(entries), "files", flush=True)
        self.metrics["artifact_seconds"] = round(perf_counter() - artifact_start, 3)
        backup = root / ("candidate.sqlite3" if self.candidate else "baseline.sqlite3")
        restored = root / ("candidate-restored" if self.candidate else "baseline-restored")
        restored.mkdir()
        recovery_start = perf_counter()
        self.cli("backup", "--out", backup)
        self.cli("--workspace", restored, "restore", backup)
        rows = database_rows(self.workspace / ".agentrelay/workspace.sqlite3")
        assert database_rows(restored / ".agentrelay/workspace.sqlite3") == rows
        self.metrics["recovery_seconds"] = round(perf_counter() - recovery_start, 3)
        self.metrics["elapsed_seconds"] = round(perf_counter() - start, 3)
        return backup, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-src", type=Path, required=True)
    parser.add_argument("--candidate-src", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="agentrelay-comparison-") as directory:
        root = Path(directory)
        baseline_root, candidate_root = root / "baseline", root / "candidate"
        baseline_root.mkdir()
        candidate_root.mkdir()
        baseline = Run(args.baseline_src.resolve(), baseline_root, False)
        candidate = Run(args.candidate_src.resolve(), candidate_root, True)
        source, original = baseline.workflow(root)
        candidate.workflow(root)
        print("METRICS", json.dumps({"baseline": baseline.metrics, "candidate": candidate.metrics}), flush=True)

        # Migrate an actual v0.1 workflow snapshot in a separate disposable
        # live workspace, then verify original recovery and restored records.
        migration = root / "legacy-copy"
        marker = migration / ".agentrelay"
        marker.mkdir(parents=True)
        live = marker / "workspace.sqlite3"
        shutil.copyfile(source, live)
        baseline_bytes = live.read_bytes()
        first_backup = root / "before-upgrade.sqlite3"
        candidate.cli("--workspace", migration, "backup", "--out", first_backup)
        assert live.read_bytes() == baseline_bytes
        assert database_rows(first_backup) == original
        candidate.cli("--workspace", migration, "status", "--format", "json")
        recovery = list(marker.glob("pre-upgrade-schema-3-*.sqlite3"))
        assert len(recovery) == 1 and database_rows(recovery[0]) == original
        current = database_rows(live)
        for name, rows in original.items():
            if name != "schema_migrations":
                assert current[name] == rows, name
        restored = root / "migrated-restored"
        restored.mkdir()
        candidate.cli("--workspace", restored, "restore", first_backup)
        restored_rows = database_rows(restored / ".agentrelay/workspace.sqlite3")
        for name, rows in original.items():
            if name != "schema_migrations":
                assert restored_rows[name] == rows, name
        print("Legacy schema 3 backup-first, validated recovery, live upgrade and staged restore: all original rows retained.")


if __name__ == "__main__":
    main()
