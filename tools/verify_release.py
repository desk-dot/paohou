"""Verify a Paohou ZIP without extracting or executing its contents."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile

ROOT = "paohou-workspace/"
REQUIRED = {"start-paohou.cmd", "bootstrap.py", "requirements.txt", "streamlit_app.py", "README.md"}


def verify(path, allow_dirty=False):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [item.filename for item in infos]
        if len(names) != len(set(names)) or len(names) > 5000:
            raise ValueError("压缩包含重复路径或文件数超限")
        if sum(item.file_size for item in infos) > 100 * 1024 * 1024:
            raise ValueError("压缩包解压后超过100MiB，不符合纯源码发布包约定")
        for name in names:
            parts = PurePosixPath(name).parts
            if not name.startswith(ROOT) or "\\" in name or ":" in name or ".." in parts:
                raise ValueError("压缩包包含异常路径")
            if any(part.lower().startswith(".venv") or part.lower() in (".git", "private", "uploads") for part in parts):
                raise ValueError("压缩包包含环境或私人目录")
        if ROOT + "RELEASE.json" not in names:
            raise ValueError("缺少RELEASE.json")
        manifest = json.loads(archive.read(ROOT + "RELEASE.json"))
        if not isinstance(manifest, dict):
            raise ValueError("发布清单应为对象")
        checksums = manifest.get("files_sha256")
        if not isinstance(checksums, dict) or not REQUIRED <= checksums.keys():
            raise ValueError("发布清单不完整")
        expected = {ROOT + name for name in checksums} | {ROOT + "RELEASE.json"}
        if set(names) != expected:
            raise ValueError("文件清单与压缩包不一致")
        if not isinstance(manifest.get("commit"), str) or len(manifest["commit"]) != 40 \
                or any(c not in "0123456789abcdef" for c in manifest["commit"]):
            raise ValueError("源提交号无效")
        if type(manifest.get("working_tree_dirty")) is not bool:
            raise ValueError("缺少工作区状态")
        if manifest["working_tree_dirty"] and not allow_dirty:
            raise ValueError("压缩包来自有未提交改动的工作区")
        for name, expected_digest in checksums.items():
            digest = hashlib.sha256(archive.read(ROOT + name)).hexdigest()
            if digest != expected_digest:
                raise ValueError(f"文件校验失败：{name}")
        bad = archive.testzip()
        if bad:
            raise ValueError(f"ZIP CRC校验失败：{bad}")
    path = Path(path)
    return {"verified": True, "files": len(checksums), "commit": manifest["commit"],
            "working_tree_dirty": manifest["working_tree_dirty"], "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "limit": "验证包内一致性；哈希不是发布者数字签名，也不证明功能质量。"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--allow-dirty", action="store_true", help="仅用于未提交候选包")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(verify(args.zip, args.allow_dirty), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        print(f"发布包校验失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
