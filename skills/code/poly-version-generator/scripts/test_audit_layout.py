#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`audit_layout.py` 的判据自检 —— 不依赖真实版本区：

    python poly-version-generator/scripts/test_audit_layout.py

覆盖三处判据：
  · 二进制资源被当源码做用词检查（`src/img/bg2.jpg` 字节凑出 `v30`）→ 必须跳过
  · `source_root` 声明的源码根可以是多层（`demo/src`），源码集与允许目录随之变
  · 区文档没声明 `source_root` 时必须拒绝运行 —— 本技能不默认 `vNN/src/`

退出码 0 = 全通过；1 = 断言失败。
"""

from __future__ import annotations

import dataclasses
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_layout as A      # noqa: E402

def _mk_area(root: Path, source_root: str = "src") -> Path:
    """造一个最小的版本区：area/v01/<source_root>/..."""
    area = root / "Demo" / "poly-demo"
    (area / "v01" / source_root).mkdir(parents=True)
    (area / "v01" / source_root / "Main.java").write_text(
        "public class Main { public static void main(String[] a){} }\n", encoding="utf-8")
    return area

def main() -> int:
    d = Path(tempfile.mkdtemp())
    try:
        area = _mk_area(d)
        flat = A.POLY_VERSION

        # 文本源码：能解码。用词检查要扫到它。
        (area / "v01" / "src" / "Main.java").write_text(
            "public class Main { /* v30 */ }\n", encoding="utf-8")
        files = {str(p) for p in A._source_files(area / "v01", flat)}
        assert any(f.endswith("Main.java") for f in files), files

        # 二进制资源：不能当文本读，必须被筛掉 —— 否则字节凑出的「v30」造成假阳性。
        jpg = area / "v01" / "src" / "bg2.jpg"
        jpg.write_bytes(bytes(range(256)) * 4 + b"v30")
        assert not A._is_text_file(jpg), "二进制文件不该判为文本"
        files = {str(p) for p in A._source_files(area / "v01", flat)}
        assert not any(f.endswith("bg2.jpg") for f in files), files

        # 源码根不存在的版本：平静返回空。
        (area / "v02").mkdir()
        assert A._source_files(area / "v02", flat) == []

        # ── source_root 可以是多层包装（demo/src）──
        wrapped = _mk_area(d / "w", "demo/src")
        prof = dataclasses.replace(flat, source_root="demo/src")
        files = {str(p) for p in A._source_files(wrapped / "v01", prof)}
        assert any(f.endswith("Main.java") for f in files), files
        # 包装层 demo/ 必须算允许的顶层目录，否则整批误报「多出目录」。
        assert "demo" in A._allowed_root_dirs({}, prof)
        # 声明 demo/src 时，源码集不能把 vNN/src 下的文件算进来。
        assert not A._source_files(wrapped / "v01", flat), "src 不该被当源码根"

        # ── 未声明 source_root 必须拒绝运行 ──
        (area / "项目总结.md").write_text("- `profile` = `poly-version`\n", encoding="utf-8")
        try:
            A.require_source_root(area)
        except SystemExit:
            pass
        else:
            raise AssertionError("未声明 source_root 时应拒绝运行")

        # 声明后能读出归一值；含 `..` 的必须被拒。
        (area / "项目总结.md").write_text(
            "- `source_root` = `demo/src`\n", encoding="utf-8")
        assert A.require_source_root(area) == "demo/src"
        for bad in ("../x", "/abs", "  "):
            try:
                A._normalize_source_root(bad)
            except SystemExit:
                continue
            raise AssertionError(f"非法 source_root 应被拒：{bad!r}")
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("SELF-CHECK OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
