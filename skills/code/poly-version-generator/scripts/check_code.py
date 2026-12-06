#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""poly-version-generator 的「运行期」检查：每个 vNN 必须**独立编译通过**。"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

def _setup_stdout() -> None:
    """Windows GBK 控制台编不出 `⚠`/`√`：降级为 `?`，别中断整个检查。"""
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

SOURCE_EXTS: tuple[str, ...] = (".java",)

PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+(?:\.\*)?)\s*;", re.M)
TYPE_RE = re.compile(r"^\s*(?:public\s+|final\s+|abstract\s+|sealed\s+|non-sealed\s+)*"
                     r"(?:class|interface|enum|record)\s+(\w+)", re.M)

NON_LOCAL_PREFIXES: tuple[str, ...] = (
    "java.", "javax.", "jdk.", "sun.", "com.sun.",
    "org.w3c.", "org.xml.", "org.ietf.",
)

BUILD_DIRS: tuple[str, ...] = ("out", "bin", "target", "build", "classes")

def _posix(p: str | Path) -> str:
    return Path(p).as_posix()

def _ignored(rel: Path) -> bool:
    """与 audit_layout.py 的 IGNORE_* 保持同类：产物与 IDE 元数据不参与检查。"""
    if any(part in {"__pycache__", ".venv", ".idea", ".vscode"} for part in rel.parts):
        return True
    return rel.name.endswith((".class", ".iml", ".log", ".tmp", ".bak")) or rel.name.startswith("~$")

def find_versions(area_root: Path) -> list[Path]:
    """区里所有 `v数字` 版本目录，按名字排序。"""
    if not area_root.is_dir():
        return []
    return sorted(p for p in area_root.iterdir()
                  if p.is_dir() and re.fullmatch(r"v\d+", p.name))


def _declared_source_root(area_root: Path) -> str:
    """源码根由区文档的 `source_root` 声明；未声明就拒绝运行。

    真源在 `audit_layout.require_source_root` —— 两个脚本必须用同一个源码根，
    否则一个按 `src` 查、一个按 `demo/src` 查，结论互相矛盾。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import audit_layout as _al
    return _al.require_source_root(area_root)

def source_files(src: Path) -> list[Path]:
    """`src/` 下所有参与检查的源文件（相对 src 的路径）。"""
    if not src.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(src.rglob("*")):
        if p.is_file() and not _ignored(p.relative_to(src)) and p.suffix in SOURCE_EXTS:
            out.append(p.relative_to(src))
    return out

def declared_fqn(text: str, rel: Path) -> str:
    """源文件的**主类型**全限定名：`package a.b; class Main` → `a.b.Main`。"""
    m = PACKAGE_RE.search(text)
    pkg = m.group(1) if m else ""
    t = TYPE_RE.search(text)
    name = t.group(1) if t else rel.stem
    return f"{pkg}.{name}" if pkg else name

def check_static(version_dir: Path, source_root: str = "src") -> list[str]:
    """静态检查：重复全限定名 + 未解析的本树 import。不依赖 JDK。"""
    problems: list[str] = []
    src = version_dir / source_root
    files = source_files(src)
    if not files:
        return problems

    texts: dict[Path, str] = {
        rel: (src / rel).read_text(encoding="utf-8", errors="replace") for rel in files
    }

    seen: dict[str, list[str]] = {}
    for rel, text in texts.items():
        seen.setdefault(declared_fqn(text, rel), []).append(_posix(rel))
    for fqn, claimants in sorted(seen.items()):
        if len(claimants) > 1:
            problems.append(
                f"同类名冲突：{fqn} 被 {len(claimants)} 个文件声明（{'、'.join(claimants)}）"
                " —— 同一有效 classpath 下 javac/java 会挑错那个 .class"
            )

    known = set(seen)
    known_stems = {f.stem for f in files}
    for rel, text in texts.items():
        for imp in IMPORT_RE.findall(text):
            if imp.endswith(".*") or imp.startswith(NON_LOCAL_PREFIXES):
                continue
            if imp in known or Path(imp).name in known_stems:
                continue
            problems.append(
                f"{_posix(rel)} 的 `import {imp};` 在本树内解析不到"
                " —— 要么补源文件，要么把 jar 挂进编译命令的 -cp（外部 jar 不在本树检查范围内）"
            )
    return problems

def _tool_available(tool: str) -> bool:
    return shutil.which(tool) is not None

def check_compile(version_dir: Path, javac: str, out_root: Path,
                  source_root: str = "src") -> list[str]:
    """整套编译到**本版专属** out 目录。绝不只编入口。"""
    problems: list[str] = []
    src = version_dir / source_root
    files = source_files(src)
    if not files or not any(f.suffix == ".java" for f in files):
        return problems

    if not _tool_available(javac):
        return [f"找不到 `{javac}`，跳过编译检查（装 JDK 后重跑即可）"]

    out_dir = out_root / version_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        javac, "-encoding", "UTF-8", "-implicit:none",
        "-sourcepath", str(src),
        "-d", str(out_dir),
        *[str(src / f) for f in files if f.suffix == ".java"],
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        detail = detail.replace("\\", "/")
        for pre in (str(version_dir.parent), str(version_dir)):
            detail = detail.replace(pre.replace("\\", "/") + "/", "")
        problems.append(f"编译失败（{len(files)} 个源文件整套编译）：\n{detail}")
        return problems

    classes = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*.class"))
    mains = [c for c in classes if c.endswith("Main.class") or "Main$" in c]
    if not mains and any(f.stem.lower().endswith("main") for f in files):
        problems.append("有 *Main 源文件，但编译产物里没有对应的 Main.class —— 检查包声明或类名")
    return problems

def check_classpath_hygiene(version_dir: Path, out_root: Path,
                            source_root: str = "src") -> list[str]:
    """本版 out 目录必须专属：兄弟版本的 out 不得被复用。"""
    problems: list[str] = []
    for name in BUILD_DIRS:
        inside = version_dir / name
        if inside.is_dir():
            problems.append(
                f"版本目录里有 {name}/ —— 构建产物不属于版本产物；"
                "把它放到仓库根，且**每版一个独立 out 目录**（out/<版本名>）"
            )
    own_stems = {f.stem.split("$", 1)[0] for f in source_files(version_dir / source_root)}
    own = out_root / version_dir.name
    if own.is_dir():
        foreign = [p.name for p in own.rglob("*.class")
                   if p.stem.split("$", 1)[0] not in own_stems]
        if foreign:
            problems.append(
                f"{_posix(own)} 里出现了本版源码之外的类（{'、'.join(sorted(set(foreign))[:5])}）"
                " —— out 目录被兄弟版本污染了，删掉重建"
            )
    return problems

def audit_version(version_dir: Path, javac: str, out_root: Path,
                  source_root: str = "src") -> list[str]:
    problems = check_static(version_dir, source_root)
    problems.extend(check_classpath_hygiene(version_dir, out_root, source_root))
    problems.extend(check_compile(version_dir, javac, out_root, source_root))
    return problems

def report_path(out_root: Path, version_name: str) -> Path:
    """某版本的检查报告落在哪 —— audit_layout.py 4.7 从这里读。"""
    return out_root / "_reports" / f"{version_name}.txt"

def _write_report(out_root: Path, version_dir: Path, problems: list[str]) -> None:
    """把结果写进 out 根的 `_reports/<版本名>.txt` —— 布局审计（audit_layout.py 4.7）读它判门。"""
    mark = "√" if not problems else "×"
    lines = [f"{mark} check_code.py {version_dir.name}"]
    lines.extend(f"    - {p}" for p in problems)
    dest = report_path(out_root, version_dir.name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")

def build_run_contract(area_name: str, source_root: str = "src") -> str:
    """规范节里「编译与运行」一节的正文 —— 唯一真源，`audit_layout.py` 从这里取。"""
    out: list[str] = []
    out.append("**每个版本独立编译、独立 out、独立工作目录**（硬性）：")
    out.append("")
    out.append("```bash")
    out.append("# 在 vNN/ 里执行；每版一个独立 out 目录，绝不共用")
    out.append(f"javac -encoding UTF-8 -implicit:none -d ../out/vNN $(find {source_root} -name '*.java')")
    out.append("java  -cp ../out/vNN Main")
    out.append("```")
    out.append("")
    out.append("1. **一个版本 = 一个 out 目录 = 一个工作目录。**")
    out.append(f"2. **绝不只编入口。** 永远 `$(find {source_root} -name '*.java')` 整套编译。")
    out.append("3. **带 `-implicit:none`。**")
    out.append("")
    out.append(
        "机器检查（重复类名、未解析 import、整套编译、out 污染；报告写 `<out根>/_reports/`）："
    )
    out.append("")
    out.append("```bash")
    out.append(f"python poly-version-generator/scripts/check_code.py {area_name}")
    out.append("```")
    out.append("")
    out.append("**检查不通过就不得进入下一步**（写报告、打包提交、横向对比都不许开始）。")
    out.append("")
    return "\n".join(out)

def cmd_check(area_root: Path, only: str | None, javac: str,
              out_root: Path, source_root: str = "src") -> int:
    versions = find_versions(area_root)
    if not versions:
        print(f"× {_posix(area_root)}/ 下没有 vNN 形式的版本目录")
        return 1
    if only:
        versions = [v for v in versions if v.name == only]
        if not versions:
            print(f"× 没有版本目录 {_posix(area_root)}/{only}")
            return 1

    out_root.mkdir(parents=True, exist_ok=True)
    print(f"检查 {_posix(area_root)}/ —— 共 {len(versions)} 个版本")
    print(f"源码根：vNN/{source_root}/   （由区文档的 `source_root` 声明）")
    print(f"编译输出：{_posix(out_root)}/<版本名>/   （每版独立，绝不共用）")
    print()

    failed = 0
    for v in versions:
        problems = audit_version(v, javac, out_root, source_root)
        _write_report(out_root, v, problems)
        if problems:
            failed += 1
            print(f"× {v.name}  FAIL")
            for p in problems:
                for i, line in enumerate(p.split("\n")):
                    print(f"    - {line}" if i == 0 else f"      {line}")
        else:
            print(f"√ {v.name}  PASS")

    print()
    if failed:
        print(f"结果：{len(versions) - failed}/{len(versions)} PASS，{failed} 处未通过")
        print("→ 不得进入下一步：先修到全部 PASS 再写报告 / 打包 / 横向对比。")
        print(f"  报告已写入 {_posix(out_root)}/_reports/<版本名>.txt（审计 4.7 会读它）。")
        return 1
    print(f"结果：{len(versions)}/{len(versions)} 全部 PASS —— 可以进入下一步")
    return 0

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="check_code.py",
        description="检查各版本的编译与类路径卫生：每版独立 out、整套编译、无同名冲突。",
    )
    ap.add_argument("version_area", type=Path,
                    help="版本区目录，如 SingletonPattern/poly-singleton")
    ap.add_argument("--only", default=None, help="只检查某一个版本，如 --only v03")
    ap.add_argument("--javac", default="javac", help="编译器可执行名（默认 javac）")
    ap.add_argument("--out-root", type=Path, default=None,
                    help="编译输出根目录（默认 <版本区>/../out）")
    args = ap.parse_args(argv)

    _setup_stdout()

    area_root: Path = args.version_area
    if not area_root.is_dir():
        print(f"× 目录不存在：{_posix(area_root)}")
        return 1

    out_root = args.out_root or (area_root.parent / "out")
    out_root = out_root.resolve()
    source_root = _declared_source_root(area_root)
    return cmd_check(area_root, args.only, args.javac, out_root, source_root)

if __name__ == "__main__":
    sys.exit(main())
