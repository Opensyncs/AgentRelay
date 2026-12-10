"""Read-only diagnostics for the running Python and console entry point."""

from importlib import metadata
import os
from pathlib import Path
import shutil
import sys
import sysconfig

from . import __version__
from .presentation import safe_text

DISTRIBUTION = "agentrelay-coordinator"


def _same_path(left, right):
    if not left or not right:
        return False
    if os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right)):
        return True
    # A registered path may use a Windows short name while the imported
    # module uses its resolved long name. Compare existing file identities,
    # not their spelling, without treating inaccessible paths as a match.
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


def _same_interpreter_path(left, right):
    # Different virtual environments may link to the same Python binary.
    # Match the interpreter's location, allowing aliases of its directory,
    # rather than equating different environment entry points.
    left_dir, left_name = os.path.split(os.path.abspath(left))
    right_dir, right_name = os.path.split(os.path.abspath(right))
    return (os.path.normcase(left_name) == os.path.normcase(right_name)
            and _same_path(left_dir, right_dir))


def _which(command):
    found = shutil.which(command)
    return os.path.abspath(found) if found else None


def diagnose():
    module = Path(__file__).resolve().with_name("__init__.py")
    scripts = Path(sysconfig.get_path("scripts"))
    executable_name = "agentrelay.exe" if os.name == "nt" else "agentrelay"
    expected = scripts / executable_name
    registered = []
    installed_version = None
    installation = None
    module_registered = False
    try:
        distribution = metadata.distribution(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        pass
    else:
        installed_version = distribution.version
        installation = str(distribution.locate_file(""))
        for file in distribution.files or ():
            if file.name == executable_name:
                registered.append(os.path.abspath(distribution.locate_file(file)))
            elif file.as_posix() == "agentrelay/__init__.py":
                module_registered = _same_path(distribution.locate_file(file), module)

    found = _which("agentrelay")
    python_on_path = _which("python")
    python3_on_path = _which("python3")
    selected_python = python_on_path or python3_on_path
    python_mismatch = bool(selected_python and not _same_interpreter_path(selected_python, sys.executable))
    expected_paths = sorted(set([str(expected), *registered]))
    known = any(_same_path(found, path) for path in expected_paths)
    registered_match = any(_same_path(found, path) for path in registered)
    if not found:
        status = "missing"
    elif not known:
        status = "mismatch"
    elif not module_registered or installed_version != __version__ or not registered_match:
        status = "unverified"
    else:
        status = "matches_installation"

    guidance = [
        "Use the running interpreter explicitly: "
        f'"{sys.executable}" -m agentrelay --version (PowerShell: prefix with &).',
    ]
    if status == "missing":
        guidance.append("The console command was not found. Use an installed environment's Python "
                        "or activate its virtual environment before using agentrelay.")
    elif status != "matches_installation":
        guidance.append("The PATH command is not verified for this imported module. "
                        "Use python -m agentrelay with the intended interpreter rather than that command.")
    if not module_registered:
        guidance.append("The imported module is not verified as a regular installed distribution "
                        "(source checkout, editable install, or shadowed module). "
                        f"For offline source use, if this is the intended checkout, set PYTHONPATH to "
                        f'"{module.parent.parent}" before invoking its module from your project.')
    if python_mismatch:
        guidance.append("PATH resolves python differently from the running interpreter; "
                        "use the explicit interpreter path.")
    guidance.append("For an offline installation in the intended environment, use "
                    f'"{sys.executable}" -m pip install --no-index --no-deps PATH_TO_VERIFIED_WHEEL '
                    "(PowerShell: prefix with &). "
                    "The distribution name is agentrelay-coordinator; do not install unrelated agentrelay packages.")
    return {
        "version": __version__,
        "python": {"executable": sys.executable, "version": sys.version.split()[0],
                   "prefix": sys.prefix, "base_prefix": sys.base_prefix,
                   "virtual_environment": sys.prefix != sys.base_prefix,
                   "path_executable": python_on_path, "path_python3": python3_on_path,
                   "path_mismatch": python_mismatch},
        "installation": {"distribution": DISTRIBUTION, "distribution_version": installed_version,
                         "distribution_location": installation, "module_file": str(module),
                         "module_registered": module_registered},
        "console": {"expected_path": str(expected), "registered_paths": registered,
                    "path_executable": found, "status": status},
        "guidance": guidance,
        "limitations": "PATH lookup does not inspect shell aliases or execute discovered programs; "
                       "a matching path does not authenticate a launcher or prove its interpreter.",
    }


def render_diagnostics(data):
    python, installation, console = data["python"], data["installation"], data["console"]
    lines = [
        f"AgentRelay {data['version']} environment",
        f"Python: {python['version']} ({python['executable']})",
        f"Virtual environment: {python['virtual_environment']}",
        f"PATH python: {python['path_executable'] or '(not found)'}",
        f"PATH python3: {python['path_python3'] or '(not found)'}",
        f"Python PATH mismatch: {python['path_mismatch']}",
        f"Imported module: {installation['module_file']}",
        f"Distribution: {installation['distribution']} "
        f"{installation['distribution_version'] or '(metadata not found)'}",
        f"Distribution location: {installation['distribution_location'] or '(not found)'}",
        f"Expected console executable: {console['expected_path']}",
        f"Registered console paths: {', '.join(console['registered_paths']) or '(none)'}",
        f"PATH agentrelay: {console['path_executable'] or '(not found)'}",
        f"Console status: {console['status']}",
        "", "Next steps:", *[f"  - {line}" for line in data["guidance"]],
        "", data["limitations"],
    ]
    return "\n".join(safe_text(line) for line in lines)
