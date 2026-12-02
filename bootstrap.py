"""Portable Windows launcher. Rebuild an unusable environment without deleting it."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def probe(interpreter, environment=None):
    code = "import sys,json; print(json.dumps({'version':list(sys.version_info[:3]),'prefix':sys.prefix}))"
    try:
        result = subprocess.run([str(interpreter), "-c", code], capture_output=True,
                                text=True, encoding="utf-8", timeout=20)
        details = json.loads(result.stdout) if result.returncode == 0 else {}
        valid = tuple(details.get("version", [])) >= (3, 10)
        if environment is not None:
            valid = valid and Path(details.get("prefix", "")).resolve() == environment.resolve()
        return valid, details
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, {}


def ensure_environment(project):
    project = Path(project).resolve()
    environment = project / ".venv"
    interpreter = environment / "Scripts" / "python.exe"
    valid, _ = probe(interpreter, environment)
    if valid:
        return interpreter
    if environment.exists():
        if environment.is_symlink() or environment.resolve().parent != project:
            raise RuntimeError(".venv points outside this project. Move that link yourself, then start again.")
        backup = project / (".venv.invalid-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
        environment.rename(backup)
        print(f"Saved unusable environment as {backup.name}. Creating a local environment...", flush=True)
    result = subprocess.run([sys.executable, "-m", "venv", str(environment)], check=False)
    if result.returncode != 0 or not probe(interpreter, environment)[0]:
        raise RuntimeError("Could not create .venv. Install Python 3.10+ with venv/pip, then retry.")
    return interpreter


def dependencies_ready(interpreter):
    try:
        return subprocess.run([str(interpreter), "-c",
                               "import streamlit; assert streamlit.__version__ == '1.65.0'"],
                              capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare and start Paohou on this computer")
    parser.add_argument("--check", action="store_true", help="Check environment without installing or starting")
    parser.add_argument("--prepare", action="store_true", help="Prepare environment, then exit")
    parser.add_argument("--skip-install", action="store_true", help="Only create/check Python environment")
    parser.add_argument("--demo", action="store_true", help="Use an isolated synthetic demonstration workspace")
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parent
    try:
        if sys.version_info < (3, 10):
            raise RuntimeError("Python 3.10 or newer is required.")
        if args.check:
            valid, details = probe(project / ".venv" / "Scripts" / "python.exe", project / ".venv")
            print(json.dumps({"environment_usable": valid, **details}))
            return 0 if valid else 1
        interpreter = ensure_environment(project)
        if not args.skip_install and not dependencies_ready(interpreter):
            print("Installing dependencies. First launch needs internet access...", flush=True)
            result = subprocess.run([str(interpreter), "-m", "pip", "install", "-r", str(project / "requirements.txt")])
            if result.returncode:
                raise RuntimeError("Dependency installation failed. Check network/PyPI access, then launch again.")
        if args.prepare or args.skip_install:
            print("Environment ready.")
            return 0
        environment = os.environ.copy()
        if args.demo:
            from demo_workspace import create_demo
            folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PaohouDemo-v3"
            target = folder / "runs.sqlite3"
            if not target.exists():
                print(json.dumps(create_demo(target), ensure_ascii=True), flush=True)
            environment.update(PAOHOU_DATA_DIR=str(folder), PAOHOU_DEMO="1")
            print(f"Synthetic demonstration only. Separate database: {target}", flush=True)
        return subprocess.run([str(interpreter), "-m", "streamlit", "run", str(project / "streamlit_app.py"),
                               "--server.address", "127.0.0.1"], cwd=project, env=environment).returncode
    except (RuntimeError, OSError) as exc:
        print(f"Paohou could not start: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
