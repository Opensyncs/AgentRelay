"""Smoke-test the installed release candidate from a clean, unrelated directory."""

from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4


def verify():
    distribution = metadata.distribution("agentrelay-coordinator")
    assert distribution.version == "0.2.0rc1", distribution.version
    assert not distribution.requires, distribution.requires
    executable = Path(sys.executable).with_name("agentrelay.exe" if os.name == "nt" else "agentrelay")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONIOENCODING"] = "utf-8"

    with TemporaryDirectory(prefix="agentrelay-install-") as directory:
        root = Path(directory)
        workspace = root / "working project"
        workspace.mkdir()

        def run(*arguments, code=0, confirmation=None):
            result = subprocess.run(
                [str(executable), *map(str, arguments)], cwd=workspace, env=env,
                input=confirmation, capture_output=True, encoding="utf-8", timeout=30,
            )
            if result.returncode != code:
                raise RuntimeError(f"{arguments}: expected {code}, got {result.returncode}\n"
                                   f"{result.stdout}\n{result.stderr}")
            return result.stdout

        def record(*arguments):
            return json.loads(run(*arguments))

        def save(name, data):
            path = workspace / name
            path.write_text(json.dumps(data), encoding="utf-8")
            return path

        def complete(template, **payload):
            template["id"] = str(uuid4())
            template["created_at"] = "2024-01-01T12:00:00Z"
            template["payload"].update(payload)
            return template

        assert run("--version").strip() == f"agentrelay {distribution.version}"
        assert "dashboard" in run("--help")
        assert record("doctor", "--format", "json")["installation"]["module_registered"]
        run("init", "--name", "Reading list")
        assert "Reading list" in run("status")
        project = run("project", "create", "--name", "Reading CLI").splitlines()[0][4:]
        assert project in run("project", "list")
        run("project", "show", project)
        run("project", "update", project, "--name", "Reading list CLI", "--description", "Demo")
        memory = record("memory", "add", "--project", project, "--title", "Style",
                        "--body", "Use plain text.")["id"]
        record("memory", "list", "--project", project)
        record("memory", "show", memory)
        record("memory", "update", memory, "--body", "Preserve existing output.")
        task = record("task", "create", "--project", project, "--title", "Show empty reading list",
                      "--description", "Provide a friendly empty state.", "--requirement",
                      "Preserve nonempty output.", "--criterion", "Print No books yet.",
                      "--criterion", "Preserve nonempty formatting.",
                      "--priority", "normal", "--assignee", "assistant-a")["task"]["id"]
        assert task[:8] in run("task", "list", "--project", project, "--format", "text")
        assert task[:8] in run("task", "list", "--status", "draft", "--format", "text")
        assert task[:8] in run("task", "search", "empty", "--priority", "normal", "--sort",
                           "priority", "--descending", "--format", "text")
        assert run("task", "list", "--project", project, "--format", "id").strip() == task
        record("task", "show", task)
        run("task", "summary", task)
        record("handoff", "preview", task, "--memory", memory)
        for format, filename in (("json", "handoff.json"), ("markdown", "handoff.md"),
                                 ("text", "handoff.txt")):
            record("handoff", "export", task, "--out", filename, "--format", format,
                   "--memory", memory)
            assert (workspace / filename).is_file()
        record("memory", "archive", memory)
        proposal = complete(record("proposal", "template", task), summary="Empty state",
                            proposed_changes="Print the requested message for an empty list.")
        record("proposal", "import", save("proposal.json", proposal))
        record("proposal", "show", proposal["id"])
        assert "unverified" in run("proposal", "summary", proposal["id"])
        record("review", "export", task, "--proposal", proposal["id"], "--out", "review.md",
               "--format", "markdown")
        record("review", "export", task, "--out", "review.txt", "--format", "text")
        for reviewer, verdict in (("reviewer-a", "approve"), ("reviewer-b", "changes_requested")):
            template = record("review", "template", proposal["id"])
            review = complete(template, reviewer=reviewer, verdict=verdict, summary="Design review")
            for assessment in review["payload"]["assessments"]:
                assessment["status"] = "met" if verdict == "approve" else "uncertain"
                assessment["explanation"] = "Design-level assessment; no tests run."
            record("review", "import", save(f"{reviewer}.json", review))
            record("review", "show", review["id"])
        assert len(record("review", "list", proposal["id"])) == 2
        assert record("review", "compare", proposal["id"])["conflicting_verdicts"]
        run("decision", "approve", task, "--proposal", proposal["id"], "--human", "maintainer",
            confirmation="APPROVE\n", code=3)
        run("decision", "request-changes", task, "--proposal", proposal["id"], "--human",
            "maintainer", "--explanation", "Specify regression coverage.",
            confirmation="REQUEST-CHANGES\n")
        revised = record("task", "update", task, "--reason", "Include regression coverage.",
                         "--priority", "high", "--requirement", "Keep the existing exit code.",
                         "--criterion", "Print No books yet.", "--unassign")
        assert revised["revision"]["revision"] == 2
        record("task", "show", task, "--revision", "1")
        record("handoff", "export", task, "--revision", "1", "--out", "historical.json")
        assert record("proposal", "template", task, "--revision", "1")["payload"]["handoff_id"] == (
            proposal["payload"]["handoff_id"]
        )
        record("handoff", "export", task, "--out", "revision-2.json")
        next_proposal = complete(record("proposal", "template", task), author="assistant-a",
                                 summary="Revised design",
                                 proposed_changes="Add empty and nonempty regression checks.")
        record("proposal", "import", save("proposal-2.json", next_proposal))
        record("review", "export", task, "--out", "review-2.json")
        review = complete(record("review", "template", next_proposal["id"]), reviewer="reviewer-b",
                          verdict="approve", summary="Revised design addresses criteria.")
        for assessment in review["payload"]["assessments"]:
            assessment.update(status="met", explanation="Design-level assessment.")
        record("review", "import", save("review-2-result.json", review))
        run("decision", "approve", task, "--proposal", next_proposal["id"], "--human",
            "maintainer", confirmation="APPROVE\n")
        assert record("task", "show", task)["task"]["status"] == "approved"
        assert len(record("decision", "history", task)) == 2
        record("task", "history", task)
        dependent = record("task", "create", "--project", project, "--title", "Follow-up",
                           "--criterion", "Use the approved design.", "--depends-on", task)["task"]["id"]
        record("handoff", "export", dependent, "--out", "follow-up.json")
        assert not record("task", "show", dependent)["blocked"]
        blocked = record("task", "create", "--project", project, "--title", "Await follow-up",
                         "--criterion", "Wait for approval.", "--depends-on", dependent)["task"]["id"]
        assert record("task", "show", blocked)["blocked"]
        run("handoff", "export", blocked, "--out", "blocked.json", code=3)
        assert not (workspace / "blocked.json").exists()
        (workspace / "binary.bin").write_bytes(b"\x00\xff\r\n")
        bundle = root / "review-bundle"
        manifest = record("artifact", "export", "--root", workspace, "--file", "handoff.json",
                          "--file", "binary.bin", "--out", bundle)
        assert record("artifact", "verify", bundle) == manifest
        assert (bundle / "binary.bin").read_bytes() == b"\x00\xff\r\n"
        (bundle / "binary.bin").write_bytes(b"changed")
        run("artifact", "verify", bundle, code=2)
        discarded = record("task", "create", "--project", project, "--title", "Discarded draft",
                           "--criterion", "No work needed.", "--requirement", "Example",
                           "--assignee", "assistant-a")["task"]["id"]
        record("task", "update", discarded, "--clear-requirements", "--unassign")
        run("decision", "reject", discarded, "--human", "maintainer",
            "--explanation", "Task no longer needed.", confirmation="REJECT\n")
        assert "approved" in run("dashboard")
        original = record("dashboard", "--format", "json")
        assert original["status_counts"]["approved"] == 1
        assert record("dashboard", "--format", "json", "--recent", "0")["recent_decisions"] == []
        backup = root / "backup.sqlite3"
        run("--workspace", workspace, "backup", "--out", backup)
        restored = root / "restored"
        restored.mkdir()
        run("--workspace", restored, "restore", backup)
        restored_data = record("--workspace", restored, "dashboard", "--format", "json")
        assert restored_data["tasks"] == original["tasks"]
        assert restored_data["recent_decisions"] == original["recent_decisions"]
    print(f"Installed CLI verification passed ({distribution.version}, Python {sys.version.split()[0]}).")


if __name__ == "__main__":
    verify()
