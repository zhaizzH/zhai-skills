#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`capture.py` 的判据自检 —— 不编译、不截图、不需要真实版本区："""

from __future__ import annotations

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capture as C          # noqa: E402

from PIL import Image        # noqa: E402

def _flat(path: Path, color: tuple[int, int, int], size=(500, 400)) -> None:
    Image.new("RGB", size, color).save(path)

def _textured(path: Path) -> None:
    im = Image.new("RGB", (500, 400), (0, 0, 0))
    for x in range(0, 500, 3):
        for y in range(0, 400, 3):
            if (x + y) % 7 < 3:
                im.putpixel((x, y), (255, 255, 255))
    im.save(path)

def main() -> int:
    d = Path(tempfile.mkdtemp())
    try:
        blank = d / "blank.png"
        _flat(blank, (0, 0, 0))
        assert C.check_not_blank(blank), "纯色图应被判空白"

        tiny = d / "tiny.png"
        Image.new("RGB", (10, 10), (255, 255, 255)).save(tiny)
        assert C.check_not_blank(tiny), "过小的图应被拦"

        good = d / "good.png"
        _textured(good)
        assert C.check_not_blank(good) == [], C.check_not_blank(good)

        from PIL import ImageFont, ImageDraw

        bare = ImageFont.load_default()
        assert C.missing_glyphs(bare, "中文样例文字"), \
            "内置位图字体没有中文字形，探针必须报出来"
        assert C.missing_glyphs(bare, "Sample-3 x86_64") == set(), \
            "纯 ASCII 不该被报成缺字形"
        assert C.missing_glyphs(bare, " \t\n") == set()
        assert C.missing_glyphs(bare, "​﻿") == set()

        font, name, problems = C.pick_console_font("$ java Main\nhello 123")
        assert font is not None, f"纯 ASCII 应能选到字体：{problems}"
        assert C.missing_glyphs(font, "$ java Main\nhello 123") == set(), name

        cjk = "$ java DemoMain\n中文样例第一行\n中文样例第二行"
        font, name, problems = C.pick_console_font(cjk)
        if font is None:
            assert problems, "选不到字体时必须给出试过哪些、各自缺什么"
        else:
            assert C.missing_glyphs(font, cjk) == set(), \
                f"选中的 {name} 仍画不出中文，等于换了个豆腐块"
            out_png = d / "cjk.png"
            assert C.render_console_png(cjk, "", "DemoMain", out_png) == []
            assert C.check_not_blank(out_png) == [], "渲染出的图不该是空白"

        gui_dir = d / "gui"
        gui_dir.mkdir()
        (gui_dir / "Main.java").write_text(
            "import javax.swing.JFrame;\npublic class Main {}\n", encoding="utf-8")
        assert C.is_gui(C._java_files(gui_dir)), "含 swing 应判 GUI"

        cli_dir = d / "cli"
        cli_dir.mkdir()
        (cli_dir / "Main.java").write_text(
            "public class Main { public static void main(String[] a){} }\n", encoding="utf-8")
        assert not C.is_gui(C._java_files(cli_dir)), "纯控制台不该判 GUI"

        (cli_dir / "PkgMain.java").write_text(
            "package p.q;\npublic class PkgMain { public static void main(String[] a){} }\n",
            encoding="utf-8")
        assert C.find_main_class(C._java_files(cli_dir)) == "Main", \
            C.find_main_class(C._java_files(cli_dir))
        assert C.find_main_class(C._java_files(gui_dir)) is None

        v_new = d / "area" / "v01"
        (v_new / "src").mkdir(parents=True)
        assert C.source_root(v_new) == (v_new / "src", True)
        v_old = d / "area" / "v02"
        v_old.mkdir(parents=True)
        assert C.source_root(v_old) == (v_old, False)

        assert C._feature_of("javac 21.0.11") == 21, C._feature_of("javac 21.0.11")
        assert C._feature_of("javac 1.8.0_401") == 8, C._feature_of("javac 1.8.0_401")
        assert C._feature_of('openjdk version "17.0.2" 2022-01-18') == 17
        assert C._feature_of("javac 8") == 8
        assert C._feature_of("没版本号") is None

        assert C.release_flags(8) == ["-source", "8", "-target", "8"], C.release_flags(8)
        assert C.release_flags(21) == ["--release", "21"], C.release_flags(21)
        assert C.release_flags(None) == [], C.release_flags(None)

        h8 = C.ensure_helper(d, "javac", 8)
        h21 = C.ensure_helper(d, "javac", 21)
        assert h8 != h21, "辅助类缓存目录没按目标版本隔离"

        src_root = d / "packsrc"
        (src_root / "a").mkdir(parents=True)
        (src_root / "a" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
        (src_root / "img").mkdir()
        (src_root / "img" / "h.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        zp = d / "v01-src.zip"
        C.pack_src_zip(src_root, zp, "src")
        names = set(zipfile.ZipFile(zp).namelist())
        assert names == {"src/a/Main.java", "src/img/h.png"}, names

        names = ["poly-bravo", "poly-alpha", "poly-charlie"]
        assert C.topic_no(names, "poly-alpha") == "1", C.topic_no(names, "poly-alpha")
        assert C.topic_no(names, "poly-bravo") == "2"
        assert C.topic_no(names, "poly-charlie") == "3"
        assert C.topic_no(["poly-only"], "poly-only") == "1"
        got = {C.topic_no(names, n) for n in names}
        assert got == {"1", "2", "3"}, got
        try:
            C.topic_no(names, "poly-delta")
        except ValueError:
            pass
        else:
            raise AssertionError("未列出的区应抛 ValueError，而不是拿到一个错编号")
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("SELF-CHECK OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
