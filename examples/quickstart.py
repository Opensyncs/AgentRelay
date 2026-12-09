"""Create a fictional first task and a paste-ready handoff in a new workspace."""

import argparse
from pathlib import Path

from agentrelay.errors import AgentRelayError, ConflictError
from agentrelay.presentation import safe_text
from agentrelay.projects import ProjectRepository
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import initialize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="An existing directory without a workspace")
    args = parser.parse_args()
    try:
        output = args.directory / "reading-list-handoff.md"
        if output.exists() or output.is_symlink():
            raise ConflictError("Demo handoff already exists; choose a new directory.")
        workspace = initialize(args.directory, "Reading list quick start")
        project = ProjectRepository(workspace).create("Reading list CLI")
        tasks = TaskRepository(workspace)
        task = tasks.create(project.id, TaskRevision(
            "Show empty reading list",
            "Display a friendly message when no books are saved.",
            ["Preserve nonempty list output.", "Use the Python standard library."],
            ["An empty list prints No books yet.", "Existing nonempty list output is unchanged."],
            "normal", "assistant-a",
        ))["task"]["id"]
        tasks.export(task, output, format="markdown")
        print(f"Created first handoff: {safe_text(output.resolve())}")
        print(f"Project ID: {project.id}\nTask ID: {task}")
        print("Read the handoff file and paste it into an assistant of your choice.")
        print(f"From the demo directory, run agentrelay task summary {task}")
        print("Save the returned JSON as proposal.json, then run agentrelay proposal import proposal.json.")
        return 0
    except AgentRelayError as exc:
        print(f"Error: {safe_text(exc)}")
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
