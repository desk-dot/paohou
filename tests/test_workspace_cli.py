import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).parents[1]


class WorkspaceCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.db = self.folder / "workspace.sqlite3"

    def invoke(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "workspace_cli.py"), "--db", str(self.db), *map(str, args)],
                              capture_output=True, text=True, encoding="utf-8", env=None)

    def test_preview_then_commit_then_backup_restore(self):
        csv = self.folder / "input.csv"
        csv.write_text("run_date,distance_km,duration\n2026-11-20,5,30:00\n", encoding="utf-8")
        result = self.invoke("import-csv", csv)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.invoke("import-csv", csv, "--commit").returncode, 0)
        summary = self.invoke("summary")
        self.assertEqual(json.loads(summary.stdout)["distance_km"], 5)
        backup = self.folder / "backup.json"
        self.assertEqual(self.invoke("backup", backup).returncode, 0)
        self.assertEqual(self.invoke("restore", backup, "--commit").returncode, 0)
        self.assertEqual(json.loads(self.invoke("summary").stdout)["full_run_count"], 1)

    def test_existing_output_is_never_overwritten(self):
        target = self.folder / "existing.txt"
        target.write_text("KEEP", encoding="utf-8")
        self.assertEqual(self.invoke("backup", target).returncode, 1)
        self.assertEqual(self.invoke("report", "--output", target).returncode, 1)
        self.assertEqual(target.read_text(), "KEEP")

    def test_invalid_import_exits_nonzero_and_does_not_create_database(self):
        csv = self.folder / "bad.csv"
        csv.write_text("run_date,distance_km,duration\n2026-11-20,-1,300\n", encoding="utf-8")
        self.assertEqual(self.invoke("import-csv", csv, "--commit").returncode, 1)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
