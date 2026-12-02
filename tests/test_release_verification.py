import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.verify_release import verify, REQUIRED, ROOT


class ReleaseVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "release.zip"
        self.files = {name: b"synthetic source fixture" for name in REQUIRED}

    def bundle(self, change_manifest=None, change_archive=None):
        manifest = {"commit": "a" * 40, "working_tree_dirty": False,
                    "files_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()}}
        if change_manifest:
            change_manifest(manifest)
        contents = {ROOT + name: data for name, data in self.files.items()}
        contents[ROOT + "RELEASE.json"] = json.dumps(manifest).encode()
        if change_archive:
            change_archive(contents)
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
        return self.path

    def test_clean_package_checks_all_files_and_returns_reproducible_digest(self):
        result = verify(self.bundle())
        self.assertTrue(result["verified"])
        self.assertEqual(result["files"], len(REQUIRED))
        self.assertEqual(result["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertFalse(result["working_tree_dirty"])

    def test_changed_source_is_rejected(self):
        self.bundle(change_archive=lambda files: files.update({ROOT + "bootstrap.py": b"changed"}))
        with self.assertRaisesRegex(ValueError, "文件校验失败"):
            verify(self.path)

    def test_unlisted_and_missing_files_are_rejected(self):
        for mutate in (lambda files: files.update({ROOT + "extra.txt": b"unlisted"}),
                       lambda files: files.pop(ROOT + "bootstrap.py")):
            self.bundle(change_archive=mutate)
            with self.assertRaisesRegex(ValueError, "清单"):
                verify(self.path)

    def test_private_paths_and_traversal_are_rejected_before_reading(self):
        for name in ("../escape", ROOT + "../escape", ROOT + ".venv/Scripts/python.exe",
                     ROOT + "private/real.json", "C:/absolute.txt", ROOT + "dir\\file.py"):
            with self.subTest(name=name):
                self.bundle(change_archive=lambda files: files.update({name: b"private fixture"}))
                with self.assertRaises(ValueError):
                    verify(self.path)

    def test_dirty_release_requires_explicit_candidate_option(self):
        self.bundle(change_manifest=lambda manifest: manifest.update(working_tree_dirty=True))
        with self.assertRaisesRegex(ValueError, "未提交"):
            verify(self.path)
        self.assertTrue(verify(self.path, allow_dirty=True)["working_tree_dirty"])

    def test_missing_manifest_and_invalid_commit_are_rejected(self):
        self.bundle(change_archive=lambda files: files.pop(ROOT + "RELEASE.json"))
        with self.assertRaisesRegex(ValueError, "RELEASE"):
            verify(self.path)
        self.bundle(change_manifest=lambda manifest: manifest.update(commit="unknown"))
        with self.assertRaisesRegex(ValueError, "提交号"):
            verify(self.path)

    def test_duplicate_archive_paths_are_rejected(self):
        self.bundle()
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.path, "a") as archive:
                archive.writestr(ROOT + "bootstrap.py", b"duplicate")
        with self.assertRaisesRegex(ValueError, "重复路径"):
            verify(self.path)
