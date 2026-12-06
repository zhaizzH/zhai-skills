#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""poly-version-generator 的目录规范：唯一真源 + 审计器 + 规范节生成器。"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path


def _setup_stdout() -> None:
    """让 stdout 在非 UTF-8 控制台（Windows GBK 是常态）下**不要抛异常**。"""
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

AREA_SUMMARY = "项目总结.md"

AREA_DOC_CANDIDATES = (AREA_SUMMARY, "CONTRACT.md")

LEGACY_AREA_DOCS = ("CONTRACT.md", "PLAN.md", "REPORT.md")

LEGACY_VERSION_DOCS = ("MANIFEST.md",)

PLACEHOLDER_RE = re.compile(r"^<[^<>]*>$")
CONFIG_RE = re.compile(
    r"`([^`]+)`\s*[:=]\s*`([^`]*)`"
    r"((?:[ \t]*,[ \t]*`[^`]+`(?![ \t]*[:=]))*)"
)
MAPPING_RE = CONFIG_RE
PROFILE_RE = CONFIG_RE

CONFIG_KEYS: tuple[str, ...] = (
    "source_root", "entry", "required", "java_checks", "code_checks",
)

CONFIG_LIST_KEYS: tuple[str, ...] = ("required",)

PROFILE_KEY = "profile"

SOURCE_ROOT_REQUIRED = """× 区文档没有声明 `source_root` —— 本技能**不默认 `vNN/src/`**。

先问清用户版本区的实际结构，再在区根 `项目总结.md` 里补一行：

    - `source_root` = `src`          # 源码直接放 vNN/src/
    - `source_root` = `demo/src`     # 外面包了一层 demo/

源码根相对 `vNN/` 写。未声明前不跑审计 —— 猜错结构会让整批版本误报 FAIL，
而那种 FAIL 反映的是「规范没覆盖这个项目」，不是「项目做错了」。"""


def _normalize_source_root(raw: str) -> str:
    """校验并归一 `source_root`：必须是 `vNN/` 下的相对路径。"""
    val = raw.strip().replace("\\", "/")
    if not val.strip():
        raise SystemExit("× `source_root` 不能为空 —— 写明源码根相对 `vNN/` 的路径，如 `src` 或 `demo/src`")
    # 绝对路径必须先拒：strip("/") 会把 `/etc` 悄悄变成 `etc`，看着像合法相对路径。
    if val.startswith("/") or re.match(r"^[A-Za-z]:", val):
        raise SystemExit(
            f"× `source_root` 必须是相对 `vNN/` 的路径，不能是绝对路径：`{raw}`")
    parts = [p for p in val.split("/") if p not in ("", ".")]
    if not parts:
        raise SystemExit(f"× `source_root` 归一后为空：`{raw}`")
    if ".." in parts:
        raise SystemExit(f"× `source_root` 不能含 `..`（必须落在 `vNN/` 内）：`{raw}`")
    return "/".join(parts)


def require_source_root(area_root: Path) -> str:
    """读区文档声明的 `source_root`；未声明就拒绝运行。

    `check_code.py` 从这里取 —— 两个脚本必须用同一个源码根，否则一个按 `src`
    查、一个按 `demo/src` 查，结论互相矛盾。
    """
    _mapping, _key, config, _doc = _read_area_meta(area_root)
    if "source_root" not in config:
        raise SystemExit(SOURCE_ROOT_REQUIRED)
    return _normalize_source_root(config["source_root"])

DEAD_MAPPING_KEYS: tuple[str, ...] = ("模块",)


def _config_pairs(text: str) -> list[tuple[str, str]]:
    """从区文档里抽出所有 `键 = 值` 对子，**保持出现次序**。"""
    pairs: list[tuple[str, str]] = []
    for line in text.split("\n"):
        m = CONFIG_RE.search(line)
        if m:
            pairs.append((m.group(1), m.group(2) + m.group(3)))
    return pairs


def _live_mapping(mapping: dict[str, str]) -> dict[str, str]:
    """滤掉已失效的映射键，只留仍然生效的（`<Xxx>`、`<报告名>` 等）。"""
    return {k: v for k, v in mapping.items() if k not in DEAD_MAPPING_KEYS}

IGNORE_DIRS: set[str] = {
    "__pycache__", ".venv", "venv", ".idea", ".vscode",
    "bin", "out", "target", "build",
    "截图",
    ".pytest_cache", ".mypy_cache",
}

IGNORE_GLOBS: list[str] = [
    "*.class", "*.jar", "*.war", "*.ear",
    "*.iml", "*.iws", "*.ipr",
    "*.py[cod]",
    "~$*", ".~*", "*~", "*.swp", "*.swo",
    "*.log", "*.tmp", "*.bak",
        "Desktop.ini", "Thumbs.db",
]


@dataclass(frozen=True)
class Profile:
    """一套版本区规矩。"""

    key: str
    title: str
    intro: str
    spec: tuple[tuple[str, bool, str], ...]
    entry: str = ""
    glob_required: tuple[tuple[str, str], ...] = ()
    java_forbidden_words: tuple[str, ...] = ()
    java_forbidden_re: re.Pattern[str] | None = None
    java_header_command_check: bool = False
    code_checks: bool = True
    allowed_root_suffixes: frozenset[str] = frozenset()
    stray_hint: str = ""
    source_root: str = "src"


JAVA_FORBIDDEN_WORDS: tuple[str, ...] = (
    "契约",
    "极简版", "务实版", "结构化版",
    "策略模式", "模板方法", "显式参数化",
)
JAVA_FORBIDDEN_RE = re.compile(r"\bv\d{2}\b")
JAVA_HEADER_COMMAND_RE = re.compile(
    r"^\s*(?:\*\s*|/\*\s*|//\s*)?(?:编译|运行)\s*[:：]?\s*(?:javac|java)\b")
JAVA_HEADER_LINES = 15

POLY_VERSION = Profile(
    key="poly-version",
    title="poly-version",
    intro="同一任务由 N 个人各写一版，整体结构相同、内部细节各异；"
          "源码根由区文档的 `source_root` 声明，本 profile 不预设它在哪。",
    spec=(),
    glob_required=(),
    java_forbidden_words=JAVA_FORBIDDEN_WORDS,
    java_forbidden_re=JAVA_FORBIDDEN_RE,
    java_header_command_check=True,
    allowed_root_suffixes=frozenset(),
    stray_hint="版本根只该有源码根（及其包装层）；IDE 文件不入库，构建产物放仓库根",
    source_root="src",
)

SOURCE_SNAPSHOT = None

PROFILES: dict[str, Profile] = {p.key: p for p in (POLY_VERSION,)}
DEFAULT_PROFILE = POLY_VERSION.key
AREA_FILES: tuple[tuple[str, str], ...] = (
    (AREA_SUMMARY, "区根**唯一一份**文档：目录规范 + 版本 → 作者映射"),
)


def _is_ignored(rel: Path) -> bool:
    """相对路径是否属于「审计不看」的产物。"""
    if any(part in IGNORE_DIRS for part in rel.parts):
        return True
    return any(fnmatch.fnmatch(rel.name, g) for g in IGNORE_GLOBS)


def _expand(tmpl: str, mapping: dict[str, str]) -> str:
    """把模板里的 `<Xxx>` / `<报告名>` / `<模块>` 换成实际名；没有映射则原样返回。"""
    out = tmpl
    for key, val in mapping.items():
        out = out.replace(f"<{key}>", val)
    return out


def _placeholder_key(tmpl: str) -> str | None:
    """`<报告名>` → `报告名`；非占位符 → None。"""
    if not tmpl.startswith("<"):
        return None
    end = tmpl.find(">")
    if end < 0:
        return None
    return tmpl[1:end]


def _is_placeholder(tmpl: str, mapping: dict[str, str]) -> bool:
    """下标是不是「还没有映射、名字待定」的必需品。"""
    key = _placeholder_key(tmpl)
    return key is not None and key not in mapping


def _classify_config(raw: list[tuple[str, str]]
                     ) -> tuple[dict[str, str], str | None, dict[str, str]]:
    """把 `键 = 值` 的原始对子分成三类：占位符映射 / profile 名 / 配置覆盖。"""
    mapping: dict[str, str] = {}
    config: dict[str, str] = {}
    profile_key: str | None = None
    seen: dict[str, list[str]] = {}

    for key, val in raw:
        key, val = key.strip(), val.strip()
        if key.startswith("<") and key.endswith(">"):
            mapping[key[1:-1]] = val
        elif key == PROFILE_KEY:
            profile_key = val
        elif key in CONFIG_KEYS:
            seen.setdefault(key, []).append(val)

    for key, vals in seen.items():
        if key in CONFIG_LIST_KEYS:
            config[key] = ", ".join(v.replace("`", "").strip() for v in vals)
        else:
            config[key] = vals[-1]
    return mapping, profile_key, config


def _read_area_meta(area_root: Path
                    ) -> tuple[dict[str, str], str | None, dict[str, str], Path | None]:
    """读区根文档里的配置行 —— 占位符映射、profile 声明、以及可选的配置覆盖。"""
    for name in AREA_DOC_CANDIDATES:
        doc = area_root / name
        if not doc.is_file():
            continue
        text = doc.read_text(encoding="utf-8", errors="replace")
        mapping, profile_key, config = _classify_config(_config_pairs(text))
        return mapping, profile_key, config, doc
    return {}, None, {}, None


def _posix(p: str | Path) -> str:
    """显示用路径：Windows 上也要正斜杠。"""
    return Path(p).as_posix()


def _source_files(version_dir: Path, profile: Profile) -> list[Path]:
    """交付源码文件集（相对 vNN/ 的路径）—— 用词检查的对象。"""
    root = Path(profile.source_root)
    src = version_dir / root
    if not src.is_dir():
        return []
    return [p for p in _actual_files(version_dir)
            if _is_under(p, root) and _is_text_file(version_dir / p)]


def _is_under(rel: Path, root: Path) -> bool:
    """`rel` 是否落在 `root` 之下（`root` 相对 vNN/，可有多层）。"""
    return rel.parts[: len(root.parts)] == root.parts

def _is_text_file(path: Path) -> bool:
    """是不是文本文件：能整份解码为 UTF-8 就算。"""
    try:
        path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return False
    return True


def _actual_files(version_dir: Path) -> list[Path]:
    """版本目录内参与审计的实际文件，已忽略产物。"""
    out: list[Path] = []
    for p in sorted(version_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(version_dir)
        if _is_ignored(rel):
            continue
        out.append(rel)
    return out


def _entry_name(mapping: dict[str, str], profile: Profile) -> str | None:
    """本 profile 的入口文件名（展开占位符后）。"""
    tmpl = profile.entry
    if not tmpl:
        return None
    return Path(_expand(tmpl, mapping)).name


def _allowed_root_names(mapping: dict[str, str], profile: Profile) -> set[str]:
    """版本根允许出现的文件/目录名（SPEC 展开后）。"""
    allowed: set[str] = set()
    for tmpl, _, _ in profile.spec:
        if tmpl.endswith("/"):
            allowed.add(Path(_expand(tmpl, mapping)).name)
    return allowed


def _allowed_root_dirs(mapping: dict[str, str], profile: Profile) -> set[str]:
    """版本根允许出现的目录名（源码根的包装层 + 弹性区）。"""
    allowed: set[str] = {Path(profile.source_root).parts[0]}
    for tmpl, _, _ in profile.spec:
        if tmpl.endswith("/"):
            allowed.add(Path(_expand(tmpl, mapping)).name)
        elif "/" in tmpl:
            allowed.add(Path(tmpl).parts[0])
    return allowed


def _stray_root_dirs(version_dir: Path, mapping: dict[str, str],
                     profile: Profile) -> list[str]:
    """版本根下不该出现的目录（源码目录、顺手建的空目录等）。"""
    allowed = _allowed_root_dirs(mapping, profile)
    return [p.name for p in sorted(version_dir.iterdir())
            if p.is_dir() and p.name not in allowed and not _is_ignored(Path(p.name))]


def _top_level_strays(version_dir: Path, mapping: dict[str, str],
                      profile: Profile) -> list[str]:
    """版本根下既不在 SPEC、后缀也不在白名单里的文件 —— 即「多出来的」。"""
    allowed = _allowed_root_names(mapping, profile)
    globs = [g for _, g in profile.glob_required]
    strays: list[str] = []
    for p in sorted(version_dir.iterdir()):
        if not p.is_file() or _is_ignored(Path(p.name)):
            continue
        if p.name in allowed or p.suffix.lower() in profile.allowed_root_suffixes:
            continue
        if any(fnmatch.fnmatch(p.name, g) for g in globs):
            continue
        strays.append(p.name)
    return strays


def audit_version(version_dir: Path, mapping: dict[str, str],
                  profile: Profile, out_root: Path | None = None) -> list[str]:
    """审计一个版本目录，返回违规描述列表（空 = PASS）。"""
    problems: list[str] = []

    for name, _ in AREA_FILES:
        if (version_dir / name).exists():
            problems.append(f"版本目录里不该有 {name}（它是区根共享的文档，只有一份）")

    root = Path(profile.source_root)
    if not (version_dir / root).is_dir():
        problems.append(f"缺源码根 {_posix(root)}/（区文档声明的 `source_root`）")
    for tmpl, required, why in profile.spec:
        if not required:
            continue

        if tmpl.endswith("/"):
            if not (version_dir / Path(tmpl)).is_dir():
                problems.append(f"缺必需目录 {_posix(tmpl)}")
            continue

        if _is_placeholder(tmpl, mapping):
            continue
        rel = root / _expand(tmpl, mapping)
        if not (version_dir / rel).is_file():
            problems.append(f"缺必需文件 {_posix(rel)}")

    if profile.java_forbidden_words or profile.java_forbidden_re \
            or profile.java_header_command_check:
        for p in sorted(_source_files(version_dir, profile)):
            text = (version_dir / p).read_text(encoding="utf-8", errors="replace")
            hits: list[str] = [w for w in profile.java_forbidden_words if w in text]
            if profile.java_forbidden_re is not None:
                hits.extend(sorted({m.group(0)
                                    for m in profile.java_forbidden_re.finditer(text)}))
            if profile.java_header_command_check:
                for lineno, line in enumerate(text.split("\n")[:JAVA_HEADER_LINES], 1):
                    if JAVA_HEADER_COMMAND_RE.match(line):
                        hits.append("头部第 %d 行的「编译/运行」命令行" % lineno)
            if hits:
                problems.append(
                    f"{_posix(p)} 里出现了 {'、'.join(hits)} —— "
                    "交付源码不得带版本号、风格名、设计模式名或本项目文档的规则简称，"
                    "也不要在文件头抄编译运行命令（那属于 README.txt）；"
                    "每份要当一个独立的人写的代码交出去，别自我命名或引用开发文档"
                )

    for d in _stray_root_dirs(version_dir, mapping, profile):
        problems.append(
            f"版本根下多出目录 {d}/（不在本 profile 的规范内；"
            f"弹性区只有 {'、'.join(sorted(_allowed_root_dirs(mapping, profile))) or '无'}）"
        )

    for stray in _top_level_strays(version_dir, mapping, profile):
        if stray in LEGACY_VERSION_DOCS:
            problems.append(
                f"版本目录里不该有 {stray} —— 每版不再各带一份文档，"
                f"其内容并入区根 {AREA_SUMMARY} 的对应版本小节"
            )
            continue
        hint = f"；{profile.stray_hint}" if profile.stray_hint else ""
        problems.append(f"多出顶层文件 {stray}（不在本 profile 的规范内{hint}）")

    if profile.code_checks:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import check_code as _cc
        reports_root = out_root or version_dir.parent.parent / "out"
        report = _cc.report_path(reports_root, version_dir.name)
        if not (version_dir / root).is_dir():
            pass
        elif not report.is_file():
            problems.append(
                "缺代码检查报告 —— 先跑 `python poly-version-generator/scripts/"
                f"check_code.py <版本区>`，全部 PASS 后再审计；报告应在 {_posix(report.parent)}/ 下"
            )
        else:
            first = report.read_text(encoding="utf-8", errors="replace").split("\n")[0].strip()
            if not first.startswith("√"):
                problems.append(
                    f"代码检查报告未通过（{_posix(report.name)} 首行：{first or '空'}）—— "
                    "修到 check_code.py 全 PASS 再重跑"
                )

    return problems


def audit_area_docs(area_root: Path) -> list[str]:
    """区根不该再有旧文档：内容应已并入唯一的 `项目总结.md`。"""
    problems: list[str] = []
    for name in LEGACY_AREA_DOCS:
        if (area_root / name).is_file():
            problems.append(
                f"区根还有 {name} —— 现在只留一份 {AREA_SUMMARY}，"
                f"把 {name} 的内容并进去后删除该文件"
            )
    return problems


def find_versions(area_root: Path) -> list[Path]:
    """找出版本区里所有 `v数字` 形式的目录，按名字排序。"""
    if not area_root.is_dir():
        return []
    return sorted(p for p in area_root.iterdir()
                  if p.is_dir() and re.fullmatch(r"v\d+", p.name))


def _apply_config(profile: Profile, config: dict[str, str],
                  notes: list[str], mapping: dict[str, str] | None = None) -> Profile:
    """把区文档里的配置覆盖应用到 profile 上，返回展开后的 profile。"""
    if "source_root" not in config:
        raise SystemExit(SOURCE_ROOT_REQUIRED)

    changes: dict[str, object] = {
        "source_root": _normalize_source_root(config["source_root"]),
    }

    if "java_checks" in config:
        raw = config["java_checks"].strip().lower()
        if raw not in ("on", "off"):
            raise SystemExit(f"× `java_checks` 只能是 `on` 或 `off`，得到 `{raw}`")
        if raw == "off":
            changes["java_forbidden_words"] = ()
            changes["java_forbidden_re"] = None
            changes["java_header_command_check"] = False

    if "code_checks" in config:
        raw = config["code_checks"].strip().lower()
        if raw not in ("on", "off"):
            raise SystemExit(f"× `code_checks` 只能是 `on` 或 `off`，得到 `{raw}`")
        changes["code_checks"] = (raw == "on")

    if "entry" in config:
        changes["entry"] = config["entry"].strip()

    if "required" in config:
        items = _split_config_list(config["required"])
        changes["spec"] = tuple((it, True, "") for it in items)
        changes["glob_required"] = ()
        notes.append(f"⚠ 区文档声明了 `required`，本次只检查这 {len(items)} 项")

    result = dataclasses.replace(profile, **changes)

    if "required" in config and mapping is not None:
        entry = _entry_name(mapping, result)
        if entry and not any(c in entry for c in "*?["):
            if not any(Path(t).name == entry for t, req, _ in result.spec if req):
                notes.append(
                    f"⚠ 区文档声明了 `required`，但清单里没有入口文件 `{entry}` —— "
                    f"`required` 一旦声明就只查列出的项，入口会失去「缺必需文件」的保护。把 `{entry}` 加进 `required`")

    return result


def _split_config_list(raw: str) -> list[str]:
    """逗号分隔的清单；支持中英文逗号。空串 → 空清单。"""
    raw = raw.strip()
    if not raw:
        return []
    return [p.strip() for p in re.split(r"[,，]", raw) if p.strip()]


def _resolve_profile(area_root: Path, explicit: str | None
                     ) -> tuple[Profile, dict[str, str], list[str]]:
    """定下本次审计/生成用哪套 profile，返回 (profile, mapping, 提示行)。"""
    mapping, doc_key, config, doc = _read_area_meta(area_root)
    notes: list[str] = []

    if explicit:
        profile = PROFILES.get(explicit)
        if profile is None:
            raise SystemExit(
                f"× 未知 profile：{explicit}（可选：{'、'.join(sorted(PROFILES))}）")
        if doc_key and doc_key != explicit:
            notes.append(f"⚠ 区文档声明的是 {doc_key}，本次按命令行给的 {explicit} 审")
        return _apply_config(profile, config, notes, mapping), mapping, notes

    key = doc_key or DEFAULT_PROFILE
    profile = PROFILES.get(key)
    if profile is None:
        raise SystemExit(
            f"× 区文档里的 profile `{key}` 不认识（可选：{'、'.join(sorted(PROFILES))}）")

    if doc_key is None:
        notes.append(
            f"⚠ 区文档里没有 `profile` 行，按默认 {DEFAULT_PROFILE} 审 —— "
            f"可在 {AREA_SUMMARY} 里补一行 `` - `profile` = `poly-version` ``"
        )
    if doc is not None and doc.name != AREA_SUMMARY:
        notes.append(
            f"⚠ 映射行读自 {doc.name}（过渡期兼容）—— "
            f"区根现在只留一份 {AREA_SUMMARY}，请把内容并过去"
        )
    return _apply_config(profile, config, notes, mapping), mapping, notes


def cmd_audit(area_root: Path, only: str | None,
              explicit_profile: str | None, out_root: Path | None = None) -> int:
    versions = find_versions(area_root)
    if not versions:
        print(f"× {_posix(area_root)}/ 下没有 vNN 形式的版本目录")
        return 1

    if only:
        versions = [v for v in versions if v.name == only]
        if not versions:
            print(f"× 没有版本目录 {_posix(area_root)}/{only}")
            return 1

    profile, mapping, notes = _resolve_profile(area_root, explicit_profile)
    live = _live_mapping(mapping)
    print(f"审计 {_posix(area_root)}/ —— 共 {len(versions)} 个版本")
    print(f"profile：{profile.title}（{profile.intro}）")
    if live:
        print("映射：" + "，".join(f"{k} → {v}" for k, v in live.items()))
    else:
        print("映射：区文档里没有映射行（本 profile 不靠映射行定位文件）")
    for dead in DEAD_MAPPING_KEYS:
        if dead in mapping:
            notes.append(
                f"⚠ 区文档里的 `<{dead}>` 映射行已失效（`.iml` 不再进版本区），删掉它")
    for n in notes:
        print(n)
    print()

    failed = 0
    for v in versions:
        problems = audit_version(v, mapping, profile, out_root)
        if problems:
            failed += 1
            print(f"× {v.name}  FAIL")
            for p in problems:
                print(f"    - {p}")
        else:
            print(f"√ {v.name}  PASS")

    total = len(versions)

    doc_problems = audit_area_docs(area_root)
    if doc_problems:
        failed += 1
        total += 1
        print()
        print("× 区根文档  FAIL")
        for p in doc_problems:
            print(f"    - {p}")

    print()
    if failed:
        print(f"结果：{total - failed}/{total} PASS，{failed} 处有待修正")
        return 1
    print(f"结果：{total}/{total} 全部 PASS")
    return 0


EMIT_HEADER = "<!-- 本节由 poly-version-generator/scripts/audit_layout.py --emit-spec 生成，勿手改 -->"

EMIT_FOOTER = "<!-- 本节结束 -->"


def _display_width(s: str) -> int:
    """终端显示宽度：CJK 与全角标点按 2 列算，其余按 1 列。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def _pad(s: str, width: int) -> str:
    """按显示宽度左对齐补空格，让 `←` 在同一列。"""
    return s + " " * max(1, width - _display_width(s))


def _tree_rows(profile: Profile, mapping: dict[str, str]) -> list[tuple[int, str]]:
    """把 AREA_FILES + 源码根 + SPEC 摊平成 (缩进级, 文本)；级 0 = 区根，级 1 = vNN/ 内，级 2 = 目录内。"""
    rows: list[tuple[int, str]] = []
    for name, why in AREA_FILES:
        note = "（本文件）" if name == AREA_SUMMARY else ""
        rows.append((0, f"{_pad(name, 24)}← 区根共享：{why}{note}"))

    rows.append((0, "vNN/"))
    root = Path(profile.source_root)
    rows.append((1, f"{_pad(_posix(root) + '/', 24)}← 必需：源码根（`source_root`）。"
                     f"内部结构自定，建议各版一致以便 diff"))
    for tmpl, required, why in profile.spec:
        mark = "必需" if required else "弹性"
        if tmpl.endswith("/"):
            rows.append((1, f"{_pad(_posix(tmpl), 24)}← {mark}：{why}"))
        elif "/" in tmpl:
            rows.append((2, Path(_expand(_posix(tmpl), mapping)).name))
        else:
            rows.append((1, f"{_pad(_expand(_posix(tmpl), mapping), 24)}← {mark}：{why}"))
    return rows


def _tree_lines(area_name: str, profile: Profile,
                mapping: dict[str, str]) -> list[str]:
    """渲染文件树。分支符号由「同级中是否最后一项」决定，缩进由级数决定。"""
    rows = _tree_rows(profile, mapping)
    lines = [f"{area_name}/"]
    for i, (lvl, text) in enumerate(rows):
        nxt = next((l for l in rows[i + 1:]), None)
        last_at_level = nxt is None or nxt[0] < lvl

        prefix = ""
        if lvl == 1:
            parent_last = all(r[0] != 0 for r in rows[i + 1:])
            prefix = "    " if parent_last else "│   "
        elif lvl == 2:
            parent_last = all(r[0] != 1 for r in rows[i + 1:])
            prefix = ("    " if parent_last else "│   ") + "    "

        if lvl == 0 and text == "vNN/":
            lines.append(f"└── {text}")
            continue
        lines.append(f"{prefix}{'└──' if last_at_level else '├──'} {text}")
    return lines


def _section_head(area_name: str, profile: Profile,
                  mapping: dict[str, str]) -> list[str]:
    """规范节的开头：标题、profile 声明、树。"""
    out: list[str] = [EMIT_HEADER, "", "## 一、目录与文件树（硬性）", ""]
    out.append(
        f"`{area_name}/` 下每版一个独立目录，互不写入。"
        "**违反下列任一条 = 审计 FAIL**；理由与排障见 `poly-version-generator/SKILL.md`。"
    )
    out.append("")
    out.append(f"- `profile` = `{profile.title}`")
    out.append(f"- `source_root` = `{profile.source_root}`")
    out.append("")
    out.append("```")
    out.extend(_tree_lines(area_name, profile, mapping))
    out.append("```")
    out.append("")
    return out


def _mapping_block(mapping: dict[str, str]) -> list[str]:
    out: list[str] = []
    live = _live_mapping(mapping)
    if live:
        out.append("**本实验的映射**（占位符 → 实际名）")
        out.append("")
        for k, v in live.items():
            out.append(f"- `<{k}>` = `{v}`")
        out.append("")
    return out


def _required_tables(profile: Profile, mapping: dict[str, str]) -> list[str]:
    """必需 / 弹性项 —— 已由树里的「必需 / 弹性」标注承担，此处不再重复成表。"""
    return []


def _doc_layer_block() -> list[str]:
    """文档层：区根只有一份 md，版本内一份不留。"""
    return []


def _footer_notes() -> list[str]:
    """收尾：一句边界声明 —— 本规范不管代码怎么写。"""
    return [
        "> 抽象方式、模块拆分、命名细节各版自定 —— 本规范只管「放在哪、叫什么」。",
        "",
    ]

def build_poly_version_section(area_name: str, mapping: dict[str, str],
                               profile: Profile = POLY_VERSION) -> str:
    """poly-version profile 的规范节（**只列硬规则，不复述理由**）。"""
    out: list[str] = _section_head(area_name, profile, mapping)
    out.extend(_mapping_block(mapping))
    out.extend(_required_tables(profile, mapping))

    src_dir = profile.source_root
    rules: list[str] = [
        f"顶层只许上表列出的目录；`{src_dir}/` 内部结构自定，审计不看。",
        f"源码根由 `source_root` 声明（当前 `{src_dir}`）—— **本技能不默认 `vNN/src/`**，"
        "换结构就改这一行。",
    ]

    if profile.entry:
        rules.append(
            "**建议**各版入口名可区分（如 `ShapeMain`、`CarMain`）以免 classpath 撞名，"
            "不强制；改名后同步区文档的 `entry` 行。"
        )

    rules.append(f"版本目录里不放任何 md —— 文档只有区根一份 `{AREA_SUMMARY}`。")
    rules.append("检查报告不放版本目录 —— 落在 `<out根>/_reports/`，审计从那里读。")

    words = profile.java_forbidden_words
    if words:
        rules.append(
            "交付源码不得出现横向对照词汇（版本号 `v01`、风格名、设计模式名、"
            f"`{words[0]}` 等）—— 每份要能当独立的人写的代码交出去。"
        )
    if profile.java_header_command_check:
        rules.append("文件头不得抄「编译 / 运行」命令行（行内提到 `javac` 不算）。")

    if profile.code_checks:
        rules.append(
            f"一版 = 一个 out 目录 = 一个工作目录；整套编译"
            f"（`$(find {src_dir} -name '*.java')`，带 `-implicit:none`），绝不只编入口。"
        )
        rules.append(
            f"先跑 `check_code.py {area_name}` 全 PASS，再跑审计 —— 未 PASS 不得进入下一步。"
        )

    out.append("**硬规则**")
    out.append("")
    for i, rule in enumerate(rules, 1):
        out.append(f"{i}. {rule}")
    out.append("")

    out.extend(_footer_notes())
    return "\n".join(out)


def build_section(area_name: str, mapping: dict[str, str], profile: Profile) -> str:
    """按 profile 生成区根文档里那一节规范，含首尾边界标记。"""
    body = build_poly_version_section(area_name, mapping, profile)
    return f"{body}\n{EMIT_FOOTER}"


def cmd_emit(area_root: Path, mapping: dict[str, str], profile: Profile,
             dest: Path | None) -> int:
    section = build_section(area_root.name, mapping, profile)
    if dest is None:
        sys.stdout.write(section + "\n")
        return 0

    parent = dest.parent
    if parent and not parent.is_dir():
        print(f"× 目标目录不存在：{_posix(parent)} —— 先建目录，或改 `-o` 指向已存在的路径")
        return 1
    dest.write_text(section + "\n", encoding="utf-8")
    print(f"√ 已写出 {_posix(dest)}（profile = {profile.title}）")
    print(f"  用它替换 {AREA_SUMMARY} 里的「一、目录与文件树」那一节；其余各节保留不动。")
    print(f"  切法是首行标记到末行 `{EMIT_FOOTER}` —— 生成物自带首尾边界，"
          "不必去找区文档里的 `---`（那种行本来就不存在）。")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="audit_layout.py",
        description="审计 n 个对照版本的目录是否符合 SPEC（本文件即规范真源）。",
    )
    ap.add_argument("version_area", type=Path,
                    help="版本区目录，如 SingletonPattern/poly-singleton-demo")
    ap.add_argument("--emit-spec", action="store_true",
                    help="生成区根文档里的规范节 markdown，而不是审计")
    ap.add_argument("-o", "--out", type=Path, default=None,
                    help="配合 --emit-spec：写到文件（不给则打到 stdout）")
    ap.add_argument("--profile", default=None,
                    help=f"指定 profile（{'、'.join(sorted(PROFILES))}）；"
                         "不给则读区文档里的 `profile` 行")
    ap.add_argument("--only", default=None,
                    help="只审计某一个版本，如 --only v03")
    ap.add_argument("--out-root", type=Path, default=None,
                    help="check_code.py 报告的所在根（默认 <版本区>/../out）")
    args = ap.parse_args(argv)

    _setup_stdout()

    area_root: Path = args.version_area
    if not area_root.is_dir():
        print(f"× 目录不存在：{_posix(area_root)}")
        return 1

    if args.emit_spec:
        if args.only:
            print("⚠ --only 对 --emit-spec 无意义，本次忽略")
        profile, mapping, notes = _resolve_profile(area_root, args.profile)
        for n in notes:
            print(n)
        return cmd_emit(area_root, mapping, profile, args.out)

    return cmd_audit(area_root, args.only, args.profile, args.out_root)


if __name__ == "__main__":
    sys.exit(main())
