"""Install the wheel and sdist independently in fresh virtual environments."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing one wheel and one sdist")
    parser.add_argument("--wheelhouse", type=Path, required=True,
                        help="Local wheels for isolated sdist build dependencies")
    args = parser.parse_args()
    directory = args.directory.resolve()
    wheel = list(directory.glob("*.whl"))
    sdist = list(directory.glob("*.tar.gz"))
    if len(wheel) != 1 or len(sdist) != 1:
        parser.error("Expected exactly one wheel and one source distribution.")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PIP_NO_INDEX"] = "1"
    env["PIP_FIND_LINKS"] = str(args.wheelhouse.resolve())
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    smoke_test = Path(__file__).with_name("verify_install.py").resolve()
    with TemporaryDirectory(prefix="agentrelay-artifacts-") as temporary:
        for index, artifact in enumerate(wheel + sdist):
            root = Path(temporary) / f"environment-{index}"
            subprocess.run([sys.executable, "-m", "venv", str(root)], check=True, env=env)
            python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            options = ["--no-index", "--no-cache-dir"]
            print(f"Verifying {artifact.name} in a fresh environment", flush=True)
            subprocess.run([str(python), "-m", "pip", "install", "--no-deps", *options,
                            str(artifact)], check=True, env=env)
            subprocess.run([str(python), "-m", "pip", "check"], check=True, env=env)
            subprocess.run([str(python), "-m", "pip", "list", "--format=freeze"], check=True, env=env)
            subprocess.run([str(python), str(smoke_test)], check=True, cwd=temporary, env=env)


if __name__ == "__main__":
    main()
