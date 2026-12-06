#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`check_code.py` 的静态检查自检 —— 不依赖 JDK，直接跑："""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_code as C          # noqa: E402


def main() -> int:
    d = Path(tempfile.mkdtemp())

    def w(rel: str, txt: str) -> None:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")

    try:
        w("v01/src/a/Main.java", "package a;\npublic class Main {}\n")
        w("v01/src/b/Main.java", "package b;\npublic class Main {}\n")
        assert C.check_static(d / "v01") == [], C.check_static(d / "v01")

        w("v02/src/p/Main.java", "package p;\npublic class Main {}\n")
        w("v02/src/p/Dup.java", "package p;\npublic class Main {}\n")
        probs = C.check_static(d / "v02")
        assert any("类名冲突" in x and "p.Main" in x for x in probs), probs

        w("v03/src/q/Main.java",
          "package q;\nimport java.util.List;\nimport foo.*;\n"
          "import nope.Missing;\npublic class Main {}\n")
        probs = C.check_static(d / "v03")
        assert len(probs) == 1 and "nope.Missing" in probs[0], probs

        w("v04/src/r/Main.java", "package r;\nimport r.Helper;\npublic class Main {}\n")
        w("v04/src/r/Helper.java", "package r;\nclass Helper {}\n")
        assert C.check_static(d / "v04") == [], C.check_static(d / "v04")

        text = C.build_run_contract("poly-x")
        for key in ("-implicit:none", "$(find src -name '*.java')", "check_code.py"):
            assert key in text, key
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("SELF-CHECK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
