#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量编译 + 运行 + 截图 + 校验，产出可提交的 `提交/` 目录。"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

GUI_WARMUP_SECONDS = 6.0
GUI_EXIT_GRACE_SECONDS = 2.0
RUN_TIMEOUT_SECONDS = 60.0
CONSOLE_IMAGE_SIZE = (1280, 720)
CONSOLE_FONT_SIZE = 16
CONSOLE_BG = (30, 30, 30)
CONSOLE_FG = (220, 220, 220)
CONSOLE_MAX_LINES = 34
CONSOLE_FONT_CANDIDATES = (
    "consola.ttf",
    "simhei.ttf",
    "simsun.ttc",
    "msyh.ttc",
)
ZERO_WIDTH_CHARS = frozenset(map(chr, (0x200B, 0x200C, 0x200D, 0xFEFF)))
BLANK_STDDEV_THRESHOLD = 3.0

SUBMISSION_DIR = "提交"

TOPIC_SEQ_BASE = 1

def _setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

def _posix(p: str | Path) -> str:
    return Path(p).as_posix()

def _rel(repo_root: Path, p: Path) -> str:
    """尽量显示成相对仓库根的路径；不在仓库内就显示绝对路径。"""
    try:
        return _posix(p.relative_to(repo_root))
    except ValueError:
        return _posix(p)

def release_flags(release: int | None) -> list[str]:
    """把目标主版本翻译成 javac 参数。"""
    if release is None:
        return []
    if release <= 8:
        return ["-source", str(release), "-target", str(release)]
    return ["--release", str(release)]


@dataclass(frozen=True)
class Artifact:
    """一个版本跑完的产物：源码根与已校验过的截图。"""
    version: str
    src_root: Path
    png: Path

def find_areas(repo_root: Path) -> list[Path]:
    """仓库根下所有 `<项目>/poly-*/` 版本区（两层深，与现有目录形状一致）。"""
    out: list[Path] = []
    for proj in sorted(repo_root.iterdir()):
        if not proj.is_dir() or proj.name.startswith(".") or proj.name == SUBMISSION_DIR:
            continue
        for area in sorted(proj.iterdir()):
            if area.is_dir() and area.name.startswith("poly-"):
                out.append(area)
    return out

def find_versions(area: Path) -> list[Path]:
    return sorted(p for p in area.iterdir()
                  if p.is_dir() and re.fullmatch(r"v\d+", p.name))

def source_root(version_dir: Path) -> tuple[Path, bool]:
    """版本里的源根。返回 (源根, 是否有独立 src/)。"""
    src = version_dir / "src"
    if src.is_dir():
        return src, True
    return version_dir, False


def topic_no(area_names: list[str], area_name: str) -> str:
    """题号 = 该项目各区按名字排序后的 1 起序号（`1`、`2`…）。"""
    ordered = sorted(set(area_names))
    try:
        return str(ordered.index(area_name) + TOPIC_SEQ_BASE)
    except ValueError:
        raise ValueError(f"题号推导漏了区：{area_name}（候选 {ordered}）")


def _feature_of(text: str) -> int | None:
    """从 `javac 21.0.11` / `javac 1.8.0_401` 里取出主版本（21 / 8）。"""
    m = re.search(r"(\d+)\.(\d+)", text)
    if m:
        major, minor = int(m.group(1)), int(m.group(2))
        return minor if major == 1 else major
    m = re.search(r"\b(\d+)\b", text)
    return int(m.group(1)) if m else None

def probe_jdk(javac: str) -> tuple[str, int | None] | None:
    """问 `javac -version` 拿到 (版本号原文, 主版本整数)。拿不到返回 None。"""
    try:
        proc = subprocess.run([javac, "-version"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except OSError:
        return None
    blob = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if not blob:
        return None
    return blob.split("\n")[0], _feature_of(blob)

def resolve_jdk(args, javac: str, java: str) -> tuple[str, str, int | None, list[str]]:
    """确定用哪个 JDK 编译/运行。返回 (javac, java, release 主版本或 None, 提示行)。"""
    notes: list[str] = []

    if args.jdk:
        home = Path(args.jdk)
        if not home.is_dir():
            raise SystemExit(f"× --jdk 指向的不是目录：{_posix(home)}")
        javac = str(home / "bin" / ("javac.exe" if os.name == "nt" else "javac"))
        java = str(home / "bin" / ("java.exe" if os.name == "nt" else "java"))
        notes.append(f"JDK 由 --jdk 指定：{_posix(home)}")
    elif args.javac != "javac" or args.java != "java":
        notes.append(f"JDK 由 --javac/--java 指定：{javac} / {java}")
    elif args.jdk_version:
        notes.append(f"JDK 由 --jdk-version {args.jdk_version} 指定")
    elif sys.stdin.isatty() and not args.no_prompt:
        probe = probe_jdk(javac)
        default = str(probe[1]) if probe else ""
        shown = probe[0] if probe else "未检测到 javac"
        prompt = f"用哪个 JDK 编译/运行？（当前 PATH 上：{shown}）"
        if default:
            prompt += f"［回车 = {default}］"
        prompt += "："
        try:
            ans = input(prompt).strip()
        except EOFError:
            print()
            ans = default
        except KeyboardInterrupt:
            print()
            raise SystemExit("× 已取消")
        if not ans:
            ans = default
        if not ans:
            raise SystemExit(
                "× 没拿到 JDK 版本，PATH 上也没有 javac。"
                "用 --jdk <JDK_HOME> 指定，或先装 JDK。")
        args.jdk_version = ans
    else:
        notes.append("非交互模式：JDK 用 PATH 上的 javac/java（要钉版本请传 --jdk 或 --jdk-version）")

    release = None
    if args.jdk_version:
        m = re.fullmatch(r"(?:1\.)?(\d+)", args.jdk_version.strip())
        if not m:
            raise SystemExit(f"× 认不出 JDK 版本：{args.jdk_version}（要的是主版本号，如 21）")
        release = int(m.group(1))

    probe = probe_jdk(javac)
    if probe is None:
        notes.append(f"⚠ 跑不了 `{javac} -version`，无法核对版本")
    else:
        actual = probe[1]
        if release is not None and actual is not None and release > actual:
            raise SystemExit(
                f"× 指定的 JDK {release} 高于实际编译器 {actual}（{probe[0]}）。"
                f"换 --jdk <JDK_HOME> 指向装了 JDK {release} 的目录。")
        notes.append(f"实际编译器：{probe[0]}")
        if release is not None:
            notes.append(f"目标版本：--release {release}")

    return javac, java, release, notes


GUI_MARKERS = ("javax.swing", "java.awt.Graphics", "extends JFrame", "extends JPanel")

def _java_files(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("*.java")) if p.is_file()]

def is_gui(java_files: list[Path]) -> bool:
    for p in java_files:
        txt = p.read_text(encoding="utf-8", errors="replace")
        if any(m in txt for m in GUI_MARKERS):
            return True
    return False

def find_main_class(java_files: list[Path]) -> str | None:
    """含 `static void main` 的类的全限定名；有多个时取最短路径的那个。"""
    hits: list[tuple[int, str]] = []
    for p in java_files:
        txt = p.read_text(encoding="utf-8", errors="replace")
        if "static void main" not in txt:
            continue
        m = re.search(r"^\s*package\s+([\w.]+)\s*;", txt, re.M)
        cls = re.search(r"^\s*(?:public\s+)?(?:final\s+)?class\s+(\w+)", txt, re.M)
        if not cls:
            continue
        name = f"{m.group(1)}.{cls.group(1)}" if m else cls.group(1)
        hits.append((len(p.parts), name))
    if not hits:
        return None
    return sorted(hits)[0][1]


def compile_version(src_root: Path, out_dir: Path, extra_src: Path | None,
                    javac: str, release: int | None = None) -> list[str]:
    """整套编译到本版专属 out。绝不只编入口。"""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = [str(p) for p in _java_files(src_root)]
    cmd = [javac, "-encoding", "UTF-8", "-implicit:none",
           "-sourcepath", str(src_root)]
    cmd += release_flags(release)
    if extra_src is not None:
        cmd += ["-cp", str(extra_src)]
    cmd += ["-d", str(out_dir), *files]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().replace("\\", "/")
        return [f"编译失败：\n{detail}"]
    return []


SCREENSHOT_HELPER_SRC = r'''
import java.awt.*;
import java.awt.image.BufferedImage;
import java.io.File;
import java.lang.reflect.Method;
import javax.imageio.ImageIO;

/** 截图助手：反射调用原 main，等窗口出现后截窗口区域。不修改被测程序一行。 */
public final class ScreenshotHelper {
    public static void main(String[] args) throws Exception {
        String mainClass = args[0];
        String outPath = args[1];
        long warmupMs = Long.parseLong(args[2]);

        Thread app = new Thread(() -> {
            try {
                Method m = Class.forName(mainClass).getMethod("main", String[].class);
                m.invoke(null, (Object) new String[0]);
            } catch (Throwable t) {
                System.err.println("__APP_ERROR__ " + t);
            }
        }, "app");
        app.setDaemon(true);
        app.start();

        // 等窗口出现（而不是死等固定时长）：最多 warmupMs，每 200ms 探一次。
        long deadline = System.currentTimeMillis() + warmupMs;
        Window target = null;
        while (System.currentTimeMillis() < deadline) {
            Thread.sleep(200);
            for (Window w : Window.getWindows()) {
                if (w.isShowing() && w.getWidth() > 50 && w.getHeight() > 50) {
                    target = w;
                    break;
                }
            }
            if (target != null) break;
        }
        if (target == null) {
            System.err.println("__NO_WINDOW__");
            System.exit(3);
        }

        // 首帧可能刚画完，再给一点时间把画面稳定下来。
        Thread.sleep(1200);

        Rectangle b = target.getBounds();
        BufferedImage img = new Robot().createScreenCapture(b);
        ImageIO.write(img, "png", new File(outPath));
        System.out.println("__SHOT_OK__ " + b.width + "x" + b.height);
        System.exit(0);
    }
}
'''

def ensure_helper(out_root: Path, javac: str, release: int | None = None) -> Path:
    """把 ScreenshotHelper 编到 out_root/_helper-<目标版本>/，返回该目录。"""
    helper_dir = out_root / f"_helper-{release if release is not None else 'path'}"
    marker = helper_dir / "ScreenshotHelper.class"
    if marker.is_file():
        return helper_dir
    helper_dir.mkdir(parents=True, exist_ok=True)
    src = helper_dir / "ScreenshotHelper.java"
    src.write_text(SCREENSHOT_HELPER_SRC, encoding="utf-8")
    cmd = [javac, "-encoding", "UTF-8"]
    cmd += release_flags(release)
    cmd += ["-d", str(helper_dir), str(src)]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise SystemExit("× 截图辅助类编译失败：\n" + (proc.stderr or proc.stdout))
    return helper_dir


def run_console(java: str, src_root: Path, out_dir: Path, main_class: str,
                cwd: Path) -> tuple[str, str]:
    """跑控制台程序，返回 (stdout, stderr)。"""
    cmd = [java, "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8",
           "-cp", os.pathsep.join([str(out_dir.resolve()),
                                   str(src_root.resolve())]), main_class]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=str(cwd),
                          timeout=RUN_TIMEOUT_SECONDS)
    return proc.stdout or "", proc.stderr or ""

def run_gui_shot(java: str, src_root: Path, out_dir: Path, helper_dir: Path,
                 main_class: str, png: Path, cwd: Path) -> list[str]:
    """跑 GUI 程序并截窗口图。返回问题列表（空 = 成功）。"""
    cmd = [java, "-Djava.awt.headless=false", "-Dfile.encoding=UTF-8",
           "-Dstdout.encoding=UTF-8",
           "-cp", os.pathsep.join([str(out_dir.resolve()),
                                   str(helper_dir.resolve()),
                                   str(src_root.resolve())]),
           "ScreenshotHelper", main_class, str(png), str(int(GUI_WARMUP_SECONDS * 1000))]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=str(cwd),
                              timeout=RUN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return [f"GUI 进程超时（{RUN_TIMEOUT_SECONDS:.0f}s 未退出）"]
    err = (proc.stderr or "") + (proc.stdout or "")
    if "__NO_WINDOW__" in err:
        return ["找不到可见窗口（程序没起来或窗口未显示）—— 若在无桌面环境运行，"
                "确认已加 -Djava.awt.headless=false 且有可用显示"]
    if "__APP_ERROR__" in err:
        line = [l for l in err.split("\n") if "__APP_ERROR__" in l][0]
        return [f"被测程序运行抛异常：{line.strip()}"]
    if proc.returncode != 0 or not png.is_file():
        return [f"截图失败（退出码 {proc.returncode}）：{err.strip()[:400]}"]
    return []

def missing_glyphs(font, text: str) -> set[str]:
    """返回 `text` 里字体画不出（会渲染成豆腐块）的字符集合。"""
    from PIL import Image, ImageDraw

    size = CONSOLE_FONT_SIZE
    probe = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(probe).text((0, 0), chr(0xFFFF), fill=255, font=font)
    notdef = probe.tobytes()

    bad: set[str] = set()
    for ch in set(text):
        if ch.isspace() or ch in ZERO_WIDTH_CHARS:
            continue
        img = Image.new("L", (size * 2, size * 2), 0)
        ImageDraw.Draw(img).text((0, 0), ch, fill=255, font=font)
        if img.tobytes() == notdef:
            bad.add(ch)
    return bad

def pick_console_font(text: str):
    """挑一个能把 `text` 全部画出来的字体。返回 (字体, 选用文件名, 问题列表)。"""
    from PIL import ImageFont

    problems: list[str] = []
    for name in CONSOLE_FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(name, CONSOLE_FONT_SIZE)
        except OSError as e:
            problems.append(f"{name}：打不开（{e}）")
            continue
        bad = missing_glyphs(font, text)
        if not bad:
            return font, name, []
        sample = "".join(sorted(bad)[:8])
        problems.append(f"{name}：缺 {len(bad)} 个字形（如 {sample}）")
    return None, "", problems

def render_console_png(stdout: str, stderr: str, main_class: str, png: Path) -> list[str]:
    """把控制台输出渲染成图。返回问题列表（空 = 成功）。"""
    from PIL import Image, ImageDraw

    lines = [f"$ java {main_class}"]
    lines += stdout.rstrip("\n").split("\n") if stdout.strip() else ["(无输出)"]
    if stderr.strip():
        lines.append("")
        lines += ["[stderr] " + l for l in stderr.rstrip("\n").split("\n")]
    if len(lines) > CONSOLE_MAX_LINES:
        lines = lines[:CONSOLE_MAX_LINES] + [f"... (共 {len(lines)} 行)"]

    font, font_name, font_problems = pick_console_font("\n".join(lines))
    if font is None:
        return ["找不到能完整渲染本输出的字体（输出里含中文而可用字体都缺 CJK 字形）。\n"
                "  试过的字体：\n" + "\n".join(f"    · {p}" for p in font_problems) +
                "\n  装一款中文字体（如 SimHei/simhei.ttf）到系统字体目录，"
                "或把它的路径加进 CONSOLE_FONT_CANDIDATES。"]

    img = Image.new("RGB", CONSOLE_IMAGE_SIZE, CONSOLE_BG)
    draw = ImageDraw.Draw(img)
    y = 18
    for line in lines:
        draw.text((18, y), line, fill=CONSOLE_FG, font=font)
        y += int(CONSOLE_FONT_SIZE * 1.35)
    img.save(png)
    return []

def check_not_blank(png: Path) -> list[str]:
    """截出来是一张纯色/空白图 = 资源没加载、窗口没画出来。"""
    from PIL import Image, ImageStat
    with Image.open(png) as im:
        im = im.convert("RGB")
        w, h = im.size
        if w < 50 or h < 50:
            return [f"截图尺寸异常（{w}x{h}）"]
        stat = ImageStat.Stat(im)
        stdev = sum(stat.stddev) / 3.0
        if stdev < BLANK_STDDEV_THRESHOLD:
            mean = tuple(round(v) for v in stat.mean)
            return [f"截图是纯色/空白（均值 {mean}，标准差 {stdev:.2f}）—— "
                    f"多半是资源没加载（确认 -cp 含 src/、cwd 为版本根）"]
    return []


def pack_src_zip(src_root: Path, zip_path: Path, keep_root_name: str) -> None:
    """把 src/** 全打（含 img/、.wav）。只打 .java 的包运行不了。"""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        files = [p for p in sorted(src_root.rglob("*")) if p.is_file()]
        for p in files:
            zf.write(p, arcname=str(Path(keep_root_name) / p.relative_to(src_root)))
        if not files:
            zf.writestr(f"{keep_root_name}/.keep", "")

def run_check_code(repo_root: Path, area: Path, checks_script: Path | None,
                   python: str, out_root: Path, javac: str) -> list[str]:
    """跑 poly-version-generator 的 check_code.py（存在才跑）。"""
    if checks_script is None or not checks_script.is_file():
        return []
    area_out = out_root / f"check-{area.parent.name}-{area.name}"
    proc = subprocess.run([python, str(checks_script), str(area),
                           "--out-root", str(area_out), "--javac", javac],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if proc.returncode != 0:
        return ["代码检查（check_code.py）未通过：\n" + (proc.stdout or "").strip()]
    return []


def process_area(repo_root: Path, area: Path, out_root: Path,
                 javac: str, java: str, python: str, checks_script: Path | None,
                 skip_check: bool, dry_run: bool,
                 release: int | None = None) -> tuple[list[str], list[Artifact]]:
    """把**一个区**编译、截图、校验完，产出暂存到 stage，但**不落提交目录**。"""
    proj = area.parent.name
    area_name = area.name
    problems: list[str] = []

    versions = find_versions(area)
    if not versions:
        return [f"{_rel(repo_root, area)} 下没有 vNN 版本目录"], []

    if not skip_check and not dry_run:
        problems += run_check_code(repo_root, area, checks_script, python, out_root, javac)
        if problems:
            return problems, []

    stage = out_root / f"stage-{proj}-{area_name}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)

    helper_dir = ensure_helper(out_root, javac, release) if not dry_run else out_root / "_helper"
    artifacts: list[Artifact] = []

    for v in versions:
        src_root, has_src = source_root(v)
        files = _java_files(src_root)
        if not files:
            problems.append(f"{v.name}：{_posix(src_root)} 下没有源文件")
            continue
        gui = is_gui(files)
        main_class = find_main_class(files)
        if main_class is None:
            problems.append(f"{v.name}：找不到含 static void main 的类")
            continue

        if dry_run:
            kind = "GUI" if gui else "控制台"
            extra = "" if has_src else "（旧布局，源根 = 版本根）"
            print(f"    · {v.name}  {kind:<4}  main={main_class}  "
                  f"文件={len(files)}{extra}")
            continue

        out_dir = out_root / f"shot-{proj}-{area_name}-{v.name}"
        errs = compile_version(src_root, out_dir, helper_dir if gui else None, javac, release)
        if errs:
            problems += [f"{v.name}：{e}" for e in errs]
            continue

        png = stage / f"{v.name}.png"
        cwd = v
        if gui:
            errs = run_gui_shot(java, src_root, out_dir, helper_dir, main_class,
                                png, cwd)
        else:
            try:
                out, serr = run_console(java, src_root, out_dir, main_class, cwd)
            except subprocess.TimeoutExpired:
                errs = [f"运行超时（{RUN_TIMEOUT_SECONDS:.0f}s）—— 控制台程序应当秒退"]
            else:
                errs = []
                if serr.strip() and "Exception" in serr:
                    errs = [f"运行期报错：{serr.strip()[:300]}"]
                else:
                    errs = render_console_png(out, serr, main_class, png)
        if errs:
            problems += [f"{v.name}：{e}" for e in errs]
            continue

        errs = check_not_blank(png)
        if errs:
            problems += [f"{v.name}：{e}" for e in errs]
            continue

        print(f"    √ {v.name}  截图 {png.stat().st_size // 1024} KB")
        artifacts.append(Artifact(version=v.name, src_root=src_root, png=png))

    return problems, artifacts


def commit_submission(repo_root: Path, proj: str, produced: list[tuple[Path, Artifact, str]],
                      sub_root: Path) -> list[str]:
    """落盘：`提交/<项目>/vNN/<题号>/src.zip` + `screenshot.png`。"""
    slot_owner: dict[str, str] = {}
    for area, _, slot in produced:
        owner = _rel(repo_root, area)
        if slot in slot_owner and slot_owner[slot] != owner:
            return [f"题号 `{slot}` 撞车：{slot_owner[slot]} 与 {owner} 都落到 `{slot}/`"]
        slot_owner[slot] = owner

    dest = sub_root / proj
    if dest.exists():
        shutil.rmtree(dest)
    written = 0
    for _, a, slot in produced:
        for_this = dest / a.version / slot
        for_this.mkdir(parents=True, exist_ok=True)
        pack_src_zip(a.src_root, for_this / "src.zip", "src")
        shutil.copy2(a.png, for_this / "screenshot.png")
        written += 1
    print(f"  → {_rel(repo_root, dest)}/vNN/<题号>/  {written} 个版本×题号")
    return []

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="capture.py",
        description="批量编译、运行、截图并打包成 提交/ 目录。",
    )
    ap.add_argument("repo_root", type=Path,
                    help="仓库根（含各 <项目>/poly-*/ 版本区的那个目录）")
    ap.add_argument("--area", action="append", default=None,
                    help="只处理指定版本区（相对仓库根，可重复），如 <项目>/poly-<实验>")
    ap.add_argument("--dry-run", action="store_true", help="只列计划，不编译不截图")
    ap.add_argument("--skip-check", action="store_true",
                    help="跳过 poly-version-generator 的 check_code.py 前置检查")
    ap.add_argument("--out-root", type=Path, default=None,
                    help="编译输出根（默认 <仓库根>/out）")
    ap.add_argument("--submission-root", type=Path, default=None,
                    help=f"提交目录根（默认 <仓库根>/{SUBMISSION_DIR}）")
    ap.add_argument("--javac", default="javac")
    ap.add_argument("--java", default="java")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--jdk", default=None,
                    help="JDK_HOME 目录（含 bin/javac）。指定后不再提问，优先于 --javac/--java")
    ap.add_argument("--jdk-version", default=None,
                    help="目标主版本号，如 21；传给 javac 的 --release，并校验不高于实际编译器")
    ap.add_argument("--no-prompt", action="store_true",
                    help="即使交互也不提问 JDK 版本（脚本/CI 用）")
    args = ap.parse_args(argv)

    _setup_stdout()

    repo_root: Path = args.repo_root
    if not repo_root.is_dir():
        print(f"× 仓库根不存在：{_posix(repo_root)}")
        return 1
    repo_root = repo_root.resolve()

    sub_root = (args.submission_root or (repo_root / SUBMISSION_DIR)).resolve()
    out_root = (args.out_root or (repo_root / "out")).resolve()
    try:
        out_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"× 建不出编译输出目录 {_posix(out_root)}：{e}")
        return 1

    if args.area:
        areas = [(repo_root / a) for a in args.area]
        missing = [a for a in areas if not a.is_dir()]
        if missing:
            print("× 版本区不存在：" + "、".join(_posix(m) for m in missing))
            return 1
    else:
        areas = find_areas(repo_root)
    if not areas:
        print(f"× {_posix(repo_root)} 下没找到 <项目>/poly-*/ 版本区")
        return 1

    if args.area:
        for proj_dir in dict.fromkeys(a.parent for a in areas):
            on_disk = sorted(p.name for p in proj_dir.iterdir()
                             if p.is_dir() and p.name.startswith("poly-"))
            given = sorted(a.name for a in areas if a.parent == proj_dir)
            if on_disk != given:
                proj = proj_dir.name
                print(f"× {proj} 有 {len(on_disk)} 个版本区（{'、'.join(on_disk)}），"
                      f"本次只给了 {len(given)} 个（{'、'.join(given)}）。")
                print("  提交/<项目>/ 是整棵重建的，只给一部分会删掉没处理的区 ——"
                      f" 请把 {proj} 的区给全，或本轮不处理它。")
                return 1

    proj_area_names: dict[str, list[str]] = {}
    for a in areas:
        proj_area_names.setdefault(a.parent.name, []).append(a.name)

    checks = repo_root / "skills/code/poly-version-generator/scripts/check_code.py"
    if not checks.is_file():
        for cand in (repo_root / ".claude/skills/poly-version-generator/scripts/check_code.py",
                     repo_root / ".agents/skills/poly-version-generator/scripts/check_code.py"):
            if cand.is_file():
                checks = cand
                break
        else:
            checks = None

    print(f"仓库：{_posix(repo_root)}")
    javac, java, release, jdk_notes = resolve_jdk(args, args.javac, args.java)
    print(f"提交目录：{_posix(sub_root)}/")
    print(f"编译输出：{_posix(out_root)}/（每版独立目录，绝不复用）")
    for n in jdk_notes:
        print(f"JDK：{n}")
    print(f"前置检查：{'check_code.py' if checks and not args.skip_check else '跳过'}")
    print(f"版本区：{len(areas)} 个" + ("（dry-run）" if args.dry_run else ""))
    print()

    failed = 0
    by_proj: dict[str, list[tuple[Path, Artifact, str]]] = {}

    for area in areas:
        proj = area.parent.name
        rel = _posix(area.relative_to(repo_root)) if area.is_relative_to(repo_root) else _posix(area)
        print(f"== {rel}")
        slot = topic_no(proj_area_names[proj], area.name)
        print(f"   题号 {slot}/（{proj} 各区按名排序："
              f"{' < '.join(sorted(proj_area_names[proj]))}）")
        problems, artifacts = process_area(
            repo_root, area, out_root, javac, java, args.python, checks,
            args.skip_check, args.dry_run, release)
        if problems:
            failed += 1
            print(f"  × FAIL")
            for p in problems:
                for i, line in enumerate(p.split("\n")):
                    print(f"      {line}" if i == 0 else f"        {line}")
        if not problems and not args.dry_run:
            no = topic_no(proj_area_names[proj], area.name)
            for a in artifacts:
                by_proj.setdefault(proj, []).append((area, a, no))
        print()

    if failed:
        print(f"× {failed}/{len(areas)} 个版本区失败 —— 未产出（或未更新）提交目录")
        print("  提交包要么完整要么没有：一个残缺的提交包比没有更糟。")
        for area in areas:
            shutil.rmtree(out_root / f"stage-{area.parent.name}-{area.name}", ignore_errors=True)
        return 1

    if not args.dry_run:
        for proj, produced in by_proj.items():
            errs = commit_submission(repo_root, proj, produced, sub_root)
            if errs:
                print(f"× {proj} 归位失败：")
                for e in errs:
                    print(f"    {e}")
                return 1

    if args.dry_run:
        print("√ dry-run 完成（未产出任何文件）")
        return 0
    for area in areas:
        shutil.rmtree(out_root / f"stage-{area.parent.name}-{area.name}", ignore_errors=True)
    print(f"√ {len(areas)}/{len(areas)} 个版本区完成 —— 提交目录在 {_posix(sub_root)}/")
    return 0

if __name__ == "__main__":
    sys.exit(main())
