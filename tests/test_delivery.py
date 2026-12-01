import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from tools.build_release import build

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows launcher integration")
class LauncherTests(unittest.TestCase):
    def test_fresh_and_broken_environment_after_relocation(self):
        with tempfile.TemporaryDirectory(prefix="paohou-") as temp:
            project = Path(temp) / "异机 解压目录" / "paohou-workspace"
            project.mkdir(parents=True)
            for name in ("start-paohou.cmd", "bootstrap.py", "requirements.txt"):
                shutil.copy2(ROOT / name, project)
            env = {**os.environ, "PAOHOU_NO_PAUSE": "1"}
            # Invoke from a different working directory; no install/network required.
            def launch(*args):
                return subprocess.run(["cmd", "/c", str(project / "start-paohou.cmd"), *args],
                                      cwd=temp, env=env, capture_output=True, timeout=120)
            first = launch("--prepare", "--skip-install")
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.assertTrue((project / ".venv/Scripts/python.exe").exists())
            check = launch("--check")
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            # Reproduce the reported copied environment pointing at a missing host Python.
            config = project / ".venv/pyvenv.cfg"
            config.write_text("home = Z:\\nonexistent-paohou-python\nversion = 3.10.0\n", encoding="utf-8")
            repaired = launch("--prepare", "--skip-install")
            self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
            backups = list(project.glob(".venv.invalid-*"))
            self.assertEqual(len(backups), 1)
            self.assertIn("nonexistent-paohou-python", (backups[0] / "pyvenv.cfg").read_text())
            self.assertEqual(launch("--check").returncode, 0)
            self.assertEqual(launch("--prepare", "--skip-install").returncode, 0)
            self.assertEqual(len(list(project.glob(".venv.invalid-*"))), 1)


class ReleaseTests(unittest.TestCase):
    def test_package_excludes_even_tracked_private_files_and_protects_existing_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "repo"
            project.mkdir()
            def git(*args):
                result = subprocess.run(["git", *args], cwd=project, capture_output=True,
                                        timeout=30, env=os.environ.copy())
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            git("init")
            names = ["start-paohou.cmd", "bootstrap.py", "requirements.txt", "streamlit_app.py", "README.md",
                     ".venv/Scripts/python.exe", ".venv.invalid-old/pyvenv.cfg", ".env",
                     ".streamlit/secrets.toml", "private/run.json", "runs.sqlite3", "model.safetensors"]
            for name in names:
                target = project / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("test-only", encoding="utf-8")
            git("add", ".")
            git("-c", "user.name=Release Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture")
            output = Path(temp) / "release.zip"
            result = build(project, output)
            self.assertFalse(result["dirty"])
            with zipfile.ZipFile(output) as archive:
                entries = archive.namelist()
                self.assertEqual(len(entries), 6)
                self.assertTrue(all(name.startswith("paohou-workspace/") for name in entries))
                manifest = json.loads(archive.read("paohou-workspace/RELEASE.json"))
                self.assertEqual(len(manifest["files_sha256"]), 5)
            before = output.read_bytes()
            with self.assertRaises(FileExistsError):
                build(project, output)
            self.assertEqual(output.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
