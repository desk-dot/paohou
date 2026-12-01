"""Package tracked project files, excluding environments, credentials and user data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile


def publishable(name):
    path = Path(name)
    parts = [part.lower() for part in path.parts]
    excluded = {".git", "__pycache__", "private", "uploads", "outputs", "node_modules"}
    if any(part in excluded or part.startswith(".venv") for part in parts):
        return False
    base = parts[-1]
    if base.startswith(".env") or base == "secrets.toml":
        return False
    return not (path.suffix.lower() in {".pyc", ".db", ".sqlite", ".sqlite3", ".zip", ".log",
                                        ".safetensors", ".pt", ".pth", ".bin", ".gguf"}
                or ".sqlite3-" in base)


def build(project, output):
    project, output = Path(project).resolve(), Path(output).resolve()
    # Serialize the mapping explicitly: Windows putenv can drop empty values when
    # an embedding host restores its environment, breaking GIT_CONFIG_VALUE_n.
    environment = os.environ.copy()
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=project, env=environment).decode("utf-8").split("\0")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project, env=environment, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=project, env=environment))
    files = {}
    for name in filter(None, names):
        if not publishable(name):
            continue
        path = project / name
        if path.is_symlink() or project not in path.resolve().parents:
            raise ValueError(f"Refusing external or linked file: {name}")
        files[name] = path.read_bytes()
    required = {"start-paohou.cmd", "bootstrap.py", "requirements.txt", "streamlit_app.py", "README.md"}
    if not required <= files.keys():
        raise ValueError("Required startup files are not tracked in Git")
    manifest = {"commit": revision, "working_tree_dirty": dirty,
                "files_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
    # Exclusive creation protects an existing release from accidental replacement.
    with output.open("xb") as target, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr("paohou-workspace/" + name.replace("\\", "/"), data)
        archive.writestr("paohou-workspace/RELEASE.json", json.dumps(manifest, indent=2))
    return {"output": str(output), "files": len(files), "commit": revision, "dirty": dirty}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(Path(__file__).resolve().parents[1], args.output), ensure_ascii=False))
