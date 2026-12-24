#!/usr/bin/env python3
"""RSI 阶段0 仓库勘察脚本（只读扫描，纯标准库）。

输入一个课程仓库的本地路径或 URL，输出 scout-report.md 骨架：
目录结构 / 章节源稿定位（zh/en）/ 代码 start-end 结构与空壳统计 /
script-replay-live 标注统计 / 依赖线索 / 离线可跑性线索 / 风险清单待填项。

只做静态只读扫描：不运行仓库代码、不安装依赖、不改仓库任何文件。
离线可跑性的最终结论仍需勘察 agent 按 roles/repo-scout.md 在隔离环境真跑。

用法:
    python3 scout.py <path-or-url> [-o 输出路径] [--clone-dir 目录] [--keep-clone]

- 本地路径存在时优先用本地（即使长得像 URL 也不克隆）。
- URL（http(s)://、git@、ssh://、git:// 或以 .git 结尾）则
  `git clone --depth 1` 到 --clone-dir 指定目录，未指定则用临时目录，
  扫描后删除临时克隆（--keep-clone 保留并在报告中注明路径）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- 常量

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".tox",
    ".mypy_cache", ".pytest_cache", ".idea", ".vscode", "dist", "build",
    ".next", "target", ".eggs",
}
TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".py", ".js", ".ts", ".tsx", ".jsx",
    ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".sh", ".html",
    ".css", ".rst", ".env", ".example", ".gitignore", "",
}
MAX_READ_BYTES = 2_000_000  # 单文件 grep 上限，防大文件拖慢/误读二进制

LANG_SEGMENTS = {
    "zh": "zh", "zh-cn": "zh", "zh_cn": "zh", "cn": "zh", "chinese": "zh",
    "en": "en", "en-us": "en", "en_us": "en", "english": "en",
}

MODE_WORDS = ("script", "replay", "live")
MODE_RE = re.compile(r"\b(script|replay|live)\b", re.IGNORECASE)
FLAG_RE = re.compile(r"--(replay|live|script)\b", re.IGNORECASE)
NIE_RE = re.compile(r"NotImplementedError")
NIE_RAISE_RE = re.compile(r"raise\s+NotImplementedError")

SECRET_PATTERNS = {
    "api_key 字样": re.compile(r"api[_-]?key", re.IGNORECASE),
    "secret 字样": re.compile(r"\bsecret\b", re.IGNORECASE),
    "password 字样": re.compile(r"\bpassword\b", re.IGNORECASE),
    "密钥/秘钥字样": re.compile(r"密钥|秘钥"),
    "环境变量读取 (environ/getenv)": re.compile(r"os\.environ|getenv\s*\("),
    ".env 引用": re.compile(r"\.env\b"),
}
NETWORK_PATTERNS = {
    "urllib": re.compile(r"\burllib\b"),
    "requests 库": re.compile(r"^\s*(?:import|from)\s+requests\b", re.MULTILINE),
    "http.client / httpx / aiohttp": re.compile(r"\b(?:http\.client|httpx|aiohttp)\b"),
    "socket": re.compile(r"^\s*(?:import|from)\s+socket\b", re.MULTILINE),
    "fetch/axios (JS)": re.compile(r"\bfetch\s*\(|\baxios\b"),
    "http(s) URL 字面量": re.compile(r"https?://"),
}

DEP_FILENAMES = {
    "requirements.txt", "pyproject.toml", "package.json", "setup.py",
    "setup.cfg", "Pipfile", "environment.yml", "environment.yaml",
    "Cargo.toml", "go.mod", "Gemfile", "composer.json",
}

PY_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+([A-Za-z_][\w]*)(?:\.[\w.]+)?\s+import\b"
    r"|import\s+([A-Za-z_][\w]*(?:\s*,\s*[A-Za-z_][\w]*)*))",
    re.MULTILINE,
)
JS_IMPORT_RE = re.compile(
    r"""(?:from\s+|require\s*\(\s*|import\s+)['"]([^'"]+)['"]"""
)
NODE_BUILTINS = {
    "fs", "path", "os", "util", "events", "stream", "http", "https",
    "crypto", "child_process", "url", "assert", "process", "buffer",
}


# ---------------------------------------------------------------- 工具

def is_url(s: str) -> bool:
    return bool(re.match(r"(https?|ssh|git)://", s)) or s.startswith("git@") \
        or s.endswith(".git")


def read_text(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_READ_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def iter_files(root: Path):
    """遍历仓库文件（相对路径 Path），跳过 SKIP_DIRS 与符号链接目录。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def rel(root: Path, p: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def md_escape(s: str) -> str:
    return s.replace("|", "\\|")


def lang_of(parts: tuple) -> str:
    for part in parts:
        lang = LANG_SEGMENTS.get(part.lower())
        if lang:
            return lang
    for part in parts:
        m = re.search(r"\.(zh|en)(?:\.|$)", part.lower())
        if m:
            return m.group(1)
    return "unknown"


def git_info(root: Path) -> list:
    """只读 git 元信息（最近提交/分支）；remote 地址脱敏后才展示。"""
    if not (root / ".git").exists() or shutil.which("git") is None:
        return []
    lines = []
    def run(*args):
        try:
            r = subprocess.run(["git", "-C", str(root), *args],
                               capture_output=True, text=True, timeout=15)
            return r.stdout.strip() if r.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""
    head = run("log", "-1", "--format=%h %cs %s")
    if head:
        lines.append(f"- 最近提交：`{md_escape(head[:120])}`")
    branch = run("rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        lines.append(f"- 当前分支：`{branch}`")
    remote = run("remote", "get-url", "origin")
    if remote:
        remote = re.sub(r"://[^/@]+@", "://***@", remote)  # 去掉可能的凭据
        lines.append(f"- origin：`{remote}`")
    return lines


# ---------------------------------------------------------------- 扫描

class Scout:
    def __init__(self, root: Path):
        self.root = root
        self.files = list(iter_files(root))
        self.rel_files = [rel(root, f) for f in self.files]
        self.sizes = {}
        for f, r in zip(self.files, self.rel_files):
            try:
                self.sizes[r] = f.stat().st_size
            except OSError:
                self.sizes[r] = 0
        self._text_cache = {}

    def text(self, r: str) -> str:
        if r not in self._text_cache:
            p = self.root / r
            self._text_cache[r] = read_text(p) if p.suffix.lower() in TEXT_EXTS \
                or p.name in DEP_FILENAMES or p.name.startswith(".env") else ""
        return self._text_cache[r]

    # ---- 1. 目录结构
    def section_structure(self) -> list:
        out = ["## 1. 目录结构", ""]
        total_size = sum(self.sizes.values())
        out.append(f"- 文件总数（不含 .git / node_modules / __pycache__ 等）："
                   f"**{len(self.files)}**，总大小约 {human_size(total_size)}")
        ext_counter = Counter(
            (Path(r).suffix.lower() or "(无扩展名)") for r in self.rel_files)
        top_ext = "、".join(f"`{e}` {c}" for e, c in ext_counter.most_common(12))
        out.append(f"- 文件类型 Top：{top_ext}")
        out.append("")
        out.append("### 顶层条目")
        out.append("")
        out.append("| 条目 | 类型 | 递归文件数 | 大小 |")
        out.append("|---|---|---:|---:|")
        top = defaultdict(lambda: [0, 0])  # name -> [count, size]
        top_files = []
        for r in self.rel_files:
            parts = r.split("/")
            if len(parts) == 1:
                top_files.append(r)
            else:
                top[parts[0]][0] += 1
                top[parts[0]][1] += self.sizes[r]
        for name in sorted(top):
            cnt, size = top[name]
            out.append(f"| `{md_escape(name)}/` | 目录 | {cnt} | {human_size(size)} |")
        for name in sorted(top_files):
            out.append(f"| `{md_escape(name)}` | 文件 | 1 | {human_size(self.sizes[name])} |")
        out.append("")
        out.append("### 关键子目录（深度 2，目录递归文件数）")
        out.append("")
        depth2 = Counter()
        for r in self.rel_files:
            parts = r.split("/")
            if len(parts) >= 3:
                depth2["/".join(parts[:2])] += 1
        if depth2:
            out.append("| 子目录 | 递归文件数 |")
            out.append("|---|---:|")
            for name in sorted(depth2):
                out.append(f"| `{md_escape(name)}/` | {depth2[name]} |")
        else:
            out.append("（无深度 ≥2 的子目录）")
        out.append("")
        readmes = [r for r in self.rel_files
                   if Path(r).name.lower().startswith("readme")]
        out.append(f"- README 文件（{len(readmes)}）："
                   + ("、".join(f"`{r}`" for r in readmes[:20]) or "无"))
        out.append("- [ ] 待填：README/路线图宣称的结构与上表实查是否一致"
                   "（不一致逐条点名，防拿错试读稿/残缺目录）")
        out.append("")
        return out

    # ---- 2. 章节源稿
    def chapter_sources(self):
        """返回 (chapter.md 列表[(rel, lang, collection, slug)], 其他源稿计数)。"""
        chapters = []
        for r in self.rel_files:
            if Path(r).name.lower() != "chapter.md":
                continue
            parts = tuple(r.split("/"))
            lang = lang_of(parts[:-1])
            if "chapters" in parts:
                i = parts.index("chapters")
                collection = "/".join(parts[:i]) or "."
                slug = parts[i + 1] if len(parts) > i + 2 else "?"
            else:
                collection = "/".join(parts[:-2]) or "."
                slug = parts[-2] if len(parts) >= 2 else "?"
            chapters.append((r, lang, collection, slug))
        return sorted(chapters)

    def section_chapters(self, chapters) -> list:
        out = ["## 2. 章节源稿定位", ""]
        by_lang = Counter(lang for _, lang, _, _ in chapters)
        out.append(f"- `chapter.md` 总数：**{len(chapters)}**"
                   f"（zh {by_lang.get('zh', 0)} / en {by_lang.get('en', 0)}"
                   f" / 未判定 {by_lang.get('unknown', 0)}）")
        out.append("- 注意：同一本书多卷/多语言/试读稿并存时总数会重复计数，"
                   "以下面按「源稿集合 × 语言」分组为准，不要把总数当章数。")
        out.append("")
        groups = defaultdict(list)
        for r, lang, collection, slug in chapters:
            groups[(collection, lang)].append((slug, r))
        out.append("### 按源稿集合 × 语言分组")
        out.append("")
        out.append("| 源稿集合 | 语言 | 章数 | 章节 slug |")
        out.append("|---|---|---:|---|")
        for (collection, lang) in sorted(groups):
            items = sorted(groups[(collection, lang)])
            slugs = "、".join(s for s, _ in items)
            out.append(f"| `{md_escape(collection)}` | {lang} | {len(items)} "
                       f"| {md_escape(slugs)} |")
        out.append("")
        # 其他源稿文件
        others = Counter()
        for r in self.rel_files:
            name = Path(r).name.lower()
            if name in ("exercises.yaml", "exercises.yml", "quiz.yaml",
                        "quiz.yml", "chapter.yaml", "chapter.yml",
                        "terms.json", "glossary.yaml", "book.yaml"):
                others[name] += 1
        if others:
            out.append("- 配套源稿文件计数："
                       + "、".join(f"`{k}` {v}" for k, v in sorted(others.items())))
        md_total = sum(1 for r in self.rel_files if r.lower().endswith(".md"))
        out.append(f"- 全仓 Markdown 文件：{md_total}（含 README/大纲/评审等非章节稿）")
        out.append("")
        for lang in ("zh", "en", "unknown"):
            items = [(r, c, s) for r, l, c, s in chapters if l == lang]
            if not items:
                continue
            title = {"zh": "zh 中文源稿", "en": "en 英文源稿",
                     "unknown": "未判定语言"}[lang]
            out.append(f"### {title}（{len(items)}）")
            out.append("")
            for r, _, _ in items:
                out.append(f"- `{r}`")
            out.append("")
        if by_lang.get("zh", 0) == 0:
            out.append("- ⚠️ 自动线索：未发现 zh 章节源稿。若确无中文稿，"
                       "勘察结论须标注「需翻译/改写，工时翻倍」并交用户确认。")
            out.append("")
        out.append("- [ ] 待填：哪一套是正式源稿、哪套是试读/旧版/下册，"
                   "与课程范围如何对应")
        out.append("- [ ] 待填：每章小节清单（标题层级）与预估分集粒度")
        out.append("")
        return out

    # ---- 3. start/end
    def start_end(self):
        """返回 {(code_root, chapter): {'start': [files], 'end': [files]}}"""
        pairs = defaultdict(lambda: {"start": [], "end": []})
        for r in self.rel_files:
            parts = r.split("/")
            for i, part in enumerate(parts[:-1]):
                if part in ("start", "end") and i >= 1:
                    chapter = parts[i - 1]
                    code_root = "/".join(parts[:i - 1]) or "."
                    pairs[(code_root, chapter)][part].append(r)
                    break
        return pairs

    def nie_stats(self, files):
        """(NotImplementedError 出现次数, raise 次数, 涉及文件数) 仅 .py。"""
        total = raises = hit_files = 0
        for r in files:
            if not r.endswith(".py"):
                continue
            text = self.text(r)
            n = len(NIE_RE.findall(text))
            if n:
                hit_files += 1
                total += n
                raises += len(NIE_RAISE_RE.findall(text))
        return total, raises, hit_files

    def section_start_end(self, pairs) -> list:
        out = ["## 3. 代码 start/end 结构", ""]
        if not pairs:
            out.append("未发现 `start/` / `end/` 目录结构。")
            out.append("- [ ] 待填：代码以什么形式组织（单目录累积 / 每章快照 / 无代码）")
            out.append("")
            return out
        by_root = defaultdict(list)
        for (root, chapter), d in pairs.items():
            by_root[root].append((chapter, d))
        total_pairs = sum(1 for d in pairs.values() if d["start"] and d["end"])
        out.append(f"- start/end 章节目录合计：**{len(pairs)}** 组，"
                   f"其中 start+end 齐全 **{total_pairs}** 组，"
                   f"缺一侧 {len(pairs) - total_pairs} 组")
        out.append("")
        out.append("### 按代码根目录汇总")
        out.append("")
        out.append("| 代码根 | 章数 | 有 start | 有 end | 两侧齐全 | 缺失章节 |")
        out.append("|---|---:|---:|---:|---:|---|")
        for root in sorted(by_root):
            items = sorted(by_root[root])
            n_start = sum(1 for _, d in items if d["start"])
            n_end = sum(1 for _, d in items if d["end"])
            both = sum(1 for _, d in items if d["start"] and d["end"])
            missing = [f"{ch}({'缺start' if not d['start'] else '缺end'})"
                       for ch, d in items if not (d["start"] and d["end"])]
            out.append(f"| `{md_escape(root)}` | {len(items)} | {n_start} | {n_end} "
                       f"| {both} | {md_escape('、'.join(missing) or '无')} |")
        out.append("")
        out.append("### 逐章明细（文件数 / 空壳 NotImplementedError）")
        out.append("")
        out.append("| 代码根 | 章 | start 文件 | end 文件 | start 空壳"
                   " (出现/raise/文件) | end 空壳 (出现/raise/文件) |")
        out.append("|---|---|---:|---:|---|---|")
        tot = Counter()
        for (root, chapter) in sorted(pairs):
            d = pairs[(root, chapter)]
            s_nie = self.nie_stats(d["start"])
            e_nie = self.nie_stats(d["end"])
            tot["s"] += s_nie[0]; tot["e"] += e_nie[0]
            tot["s_raise"] += s_nie[1]; tot["e_raise"] += e_nie[1]
            out.append(
                f"| `{md_escape(root)}` | {md_escape(chapter)} "
                f"| {len(d['start'])} | {len(d['end'])} "
                f"| {s_nie[0]}/{s_nie[1]}/{s_nie[2]} "
                f"| {e_nie[0]}/{e_nie[1]}/{e_nie[2]} |")
        out.append("")
        out.append(f"- 空壳合计：start 侧 NotImplementedError 出现 **{tot['s']}** 次"
                   f"（raise {tot['s_raise']} 次）；end 侧 **{tot['e']}** 次"
                   f"（raise {tot['e_raise']} 次）。start 有空壳属预期（学员填空），"
                   "end 仍有空壳须逐个核实是故意留白还是未完成。")
        solutions = [r for r in self.rel_files if "/solutions/" in f"/{r}"
                     or r.startswith("solutions/")]
        out.append(f"- solutions/ 下文件：{len(solutions)} 个"
                   + ("（" + "、".join(f"`{r}`" for r in solutions[:10])
                      + (" …" if len(solutions) > 10 else "") + "）"
                      if solutions else ""))
        out.append("- [ ] 待填：练习/自测归属（solutions 与 tests 对应哪章）、"
                   "start 空壳是否与源稿任务一一对应")
        out.append("")
        return out

    # ---- 4. script/replay/live
    def section_modes(self, chapters) -> list:
        out = ["## 4. script / replay / live 标注统计", ""]
        out.append("统计口径：对章节源稿 `chapter.md` 做大小写不敏感的整词 grep"
                   "（`\\b(script|replay|live)\\b`），是**词频线索**不是正式标注；"
                   "另计 `--replay`/`--live`/`--script` 命令行旗标出现次数。"
                   "逐章演示形式结论须勘察 agent 读源稿后填写。")
        out.append("")
        per_file = []
        totals = Counter()
        flag_totals = Counter()
        for r, lang, collection, slug in chapters:
            text = self.text(r)
            counts = Counter(m.lower() for m in MODE_RE.findall(text))
            flags = Counter(m.lower() for m in FLAG_RE.findall(text))
            totals.update(counts)
            flag_totals.update(flags)
            per_file.append((r, counts, flags))
        out.append(f"- 源稿词频合计：**script {totals.get('script', 0)} / "
                   f"replay {totals.get('replay', 0)} / live {totals.get('live', 0)}**"
                   f"（共 {len(chapters)} 份 chapter.md）")
        out.append(f"- 命令行旗标合计：--script {flag_totals.get('script', 0)} / "
                   f"--replay {flag_totals.get('replay', 0)} / "
                   f"--live {flag_totals.get('live', 0)}")
        # 按集合分组小计，避免多卷重复误读
        group_totals = defaultdict(Counter)
        for (r, counts, _), (_, lang, collection, _) in zip(per_file, chapters):
            group_totals[(collection, lang)].update(counts)
        out.append("")
        out.append("| 源稿集合 | 语言 | script | replay | live |")
        out.append("|---|---|---:|---:|---:|")
        for (collection, lang) in sorted(group_totals):
            c = group_totals[(collection, lang)]
            out.append(f"| `{md_escape(collection)}` | {lang} "
                       f"| {c.get('script', 0)} | {c.get('replay', 0)} "
                       f"| {c.get('live', 0)} |")
        out.append("")
        out.append("### 逐份源稿计数（仅列有命中的）")
        out.append("")
        out.append("| chapter.md | script | replay | live | --replay | --live |")
        out.append("|---|---:|---:|---:|---:|---:|")
        hit = 0
        for r, counts, flags in per_file:
            if not counts and not flags:
                continue
            hit += 1
            out.append(f"| `{md_escape(r)}` | {counts.get('script', 0)} "
                       f"| {counts.get('replay', 0)} | {counts.get('live', 0)} "
                       f"| {flags.get('replay', 0)} | {flags.get('live', 0)} |")
        if not hit:
            out.append("| （无命中） | 0 | 0 | 0 | 0 | 0 |")
        out.append("")
        out.append("- [ ] 待填：逐章演示形式分布 script（离线脚本）/ "
                   "replay（录制回放）/ live（真实调用），及离线路线能否全程跟完")
        out.append("")
        self.mode_totals = totals
        self.flag_totals = flag_totals
        return out

    # ---- 5. 依赖线索
    def section_deps(self) -> list:
        out = ["## 5. 依赖线索", ""]
        dep_files = [r for r in self.rel_files
                     if Path(r).name in DEP_FILENAMES
                     or re.match(r"requirements.*\.txt$", Path(r).name)]
        out.append(f"### 依赖声明文件（{len(dep_files)}）")
        out.append("")
        if not dep_files:
            out.append("未发现 requirements.txt / pyproject.toml / package.json 等。")
        for r in sorted(dep_files):
            out.append(f"- `{r}`（{human_size(self.sizes[r])}）")
            name = Path(r).name
            text = self.text(r)
            if name.startswith("requirements"):
                pkgs = [ln.strip() for ln in text.splitlines()
                        if ln.strip() and not ln.strip().startswith("#")]
                if pkgs:
                    out.append("  - 声明：" + "、".join(
                        f"`{md_escape(p)}`" for p in pkgs[:30])
                        + (" …" if len(pkgs) > 30 else ""))
            elif name == "package.json":
                try:
                    data = json.loads(text)
                    for key in ("dependencies", "devDependencies"):
                        deps = data.get(key) or {}
                        if deps:
                            out.append(f"  - {key}：" + "、".join(
                                f"`{k}@{v}`" for k, v in sorted(deps.items())[:30]))
                except (ValueError, AttributeError):
                    out.append("  - （package.json 解析失败，待人工查看）")
            elif name == "pyproject.toml":
                m = re.search(r"(?<!-)dependencies\s*=\s*\[(.*?)\]", text, re.DOTALL)
                if m:
                    pkgs = re.findall(r'"([^"]+)"|\'([^\']+)\'', m.group(1))
                    pkgs = [a or b for a, b in pkgs]
                    out.append("  - dependencies：" + (
                        "、".join(f"`{md_escape(p)}`" for p in pkgs[:30])
                        if pkgs else "（空）"))
                else:
                    out.append("  - 未声明 dependencies（可能纯标准库，待真跑确认）")
                build = re.search(r'\[build-system\][^\[]*?requires\s*=\s*\[(.*?)\]',
                                  text, re.DOTALL)
                if build:
                    pkgs = [a or b for a, b in
                            re.findall(r'"([^"]+)"|\'([^\']+)\'', build.group(1))]
                    if pkgs:
                        out.append("  - build-system requires：" + "、".join(
                            f"`{md_escape(p)}`" for p in pkgs[:10]))
                req = re.search(r'requires-python\s*=\s*"([^"]+)"', text)
                if req:
                    out.append(f"  - requires-python：`{req.group(1)}`")
        out.append("")
        # import 粗统计
        stdlib = getattr(sys, "stdlib_module_names", set())
        local = set()
        for r in self.rel_files:
            p = Path(r)
            if p.suffix == ".py":
                local.add(p.stem)
                # 含 .py 的目录名视为仓内包（含无 __init__.py 的命名空间包，
                # 如 desk/、taskflow/），避免误报为第三方
                local.update(part for part in p.parts[:-1]
                             if re.match(r"^[A-Za-z_]\w*$", part))
        py_files = [r for r in self.rel_files if r.endswith(".py")]
        third = defaultdict(set)   # module -> files
        third_count = Counter()
        for r in py_files:
            mods = set()
            for m in PY_IMPORT_RE.finditer(self.text(r)):
                if m.group(1):
                    mods.add(m.group(1))
                elif m.group(2):
                    for part in m.group(2).split(","):
                        mods.add(part.strip().split()[0])
            for mod in mods:
                if mod not in stdlib and mod not in local and mod != "__future__":
                    third[mod].add(r)
                    third_count[mod] += 1
        out.append(f"### Python import 粗统计（扫描 {len(py_files)} 个 .py）")
        out.append("")
        out.append("口径：行首 import/from 的顶层模块名，剔除标准库"
                   "（sys.stdlib_module_names）与仓内同名模块/包"
                   "（.py 文件名及含 .py 的目录名，含命名空间包）后，"
                   "剩余为**疑似第三方库**（粗统计，未做别名映射，如 yaml→PyYAML）。")
        out.append("")
        if third:
            out.append("| 疑似第三方模块 | 引用文件数 |")
            out.append("|---|---:|")
            for mod in sorted(third, key=lambda m: -len(third[m])):
                out.append(f"| `{mod}` | {len(third[mod])} |")
        else:
            out.append("未发现疑似第三方 Python 库（可能纯标准库，待真跑确认）。")
        out.append("")
        js_files = [r for r in self.rel_files
                    if Path(r).suffix.lower() in (".js", ".ts", ".tsx", ".jsx", ".mjs")]
        js_third = defaultdict(set)
        for r in js_files:
            for m in JS_IMPORT_RE.finditer(self.text(r)):
                spec = m.group(1)
                if spec.startswith((".", "/")):
                    continue
                pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") \
                    else spec.split("/")[0]
                if pkg not in NODE_BUILTINS and not pkg.startswith("node:"):
                    js_third[pkg].add(r)
        if js_files:
            out.append(f"### JS/TS import 粗统计（扫描 {len(js_files)} 个文件）")
            out.append("")
            if js_third:
                out.append("| 疑似第三方包 | 引用文件数 |")
                out.append("|---|---:|")
                for pkg in sorted(js_third, key=lambda m: -len(js_third[m])):
                    out.append(f"| `{md_escape(pkg)}` | {len(js_third[pkg])} |")
            else:
                out.append("未发现疑似第三方 JS/TS 包。")
            out.append("")
        self.third_party = sorted(third)
        out.append("- [ ] 待填：代码语言与版本要求、是否需要付费账号/特殊硬件"
                   "（如 Apple silicon）/真实账号登录")
        out.append("")
        return out

    # ---- 6. 离线可跑性线索
    def grep_stats(self, patterns, files):
        """{label: (总出现, 文件数, 样例路径[:8])}；不回显命中行内容。"""
        result = {}
        for label, regex in patterns.items():
            total = 0
            hit_files = []
            for r in files:
                n = len(regex.findall(self.text(r)))
                if n:
                    total += n
                    hit_files.append(r)
            result[label] = (total, len(hit_files), hit_files[:8])
        return result

    def section_offline(self) -> list:
        out = ["## 6. 离线可跑性线索（静态扫描，未运行代码）", ""]
        test_files = [r for r in self.rel_files
                      if re.match(r"test_.*\.py$", Path(r).name)
                      or re.match(r".*_test\.py$", Path(r).name)
                      or Path(r).name in ("conftest.py",)]
        test_dirs = sorted({"/".join(r.split("/")[:-1]) or "."
                            for r in test_files})
        out.append(f"- tests：**{len(test_files)}** 个 test_*.py/*_test.py/conftest.py，"
                   f"分布在 {len(test_dirs)} 个目录："
                   + ("、".join(f"`{d}/`" for d in test_dirs[:20]) or "无"))
        test_cfg = [r for r in self.rel_files if Path(r).name in
                    ("pytest.ini", "tox.ini", "setup.cfg", "Makefile")]
        out.append("- 测试/构建配置：" + ("、".join(f"`{r}`" for r in test_cfg)
                                          or "未发现 pytest.ini/tox.ini/Makefile"))
        recordings = [r for r in self.rel_files
                      if "recording" in Path(r).name.lower()
                      or "/traces/" in f"/{r}"]
        out.append(f"- 录制/回放资产（文件名含 recording 或位于 traces/）："
                   f"{len(recordings)} 个（离线 replay 路线的正面线索，待核对覆盖章节）")
        out.append("")
        code_files = [r for r in self.rel_files
                      if Path(r).suffix.lower() in
                      (".py", ".js", ".ts", ".tsx", ".jsx", ".sh")]
        env_files = [r for r in self.rel_files
                     if Path(r).name.startswith(".env")]
        real_env = [r for r in env_files
                    if not Path(r).name.endswith((".example", ".sample", ".template"))]
        out.append("### API key / 密钥字样（代码文件 grep，仅计次数不回显内容）")
        out.append("")
        out.append("| 线索 | 出现次数 | 涉及文件 | 样例路径 |")
        out.append("|---|---:|---:|---|")
        secret_stats = self.grep_stats(SECRET_PATTERNS, code_files)
        for label, (total, nfiles, samples) in secret_stats.items():
            out.append(f"| {label} | {total} | {nfiles} | "
                       + ("、".join(f"`{md_escape(s)}`" for s in samples) or "—")
                       + " |")
        out.append("")
        out.append(f"- .env 类文件 {len(env_files)} 个"
                   + ("：" + "、".join(f"`{r}`" for r in env_files[:15])
                      if env_files else ""))
        if real_env:
            out.append(f"- ⚠️ 自动线索：存在非模板 .env 文件 {len(real_env)} 个"
                       "（疑似真实密钥入仓/入画风险，人工核实，勿在报告中抄录内容）")
        out.append("")
        out.append("### 网络调用字样（代码文件 grep）")
        out.append("")
        out.append("| 线索 | 出现次数 | 涉及文件 | 样例路径 |")
        out.append("|---|---:|---:|---|")
        net_stats = self.grep_stats(NETWORK_PATTERNS, code_files)
        for label, (total, nfiles, samples) in net_stats.items():
            out.append(f"| {label} | {total} | {nfiles} | "
                       + ("、".join(f"`{md_escape(s)}`" for s in samples) or "—")
                       + " |")
        out.append("")
        out.append("- [ ] 待填（勘察 agent 真跑）：隔离环境跑 tests 与每章代表性演示，"
                   "记录通过数/失败项并与源稿输出比对")
        out.append("- [ ] 待填：跟做坑初查——start 空壳、原样问句要求、"
                   "目录/启动位置要求、版本敏感输出")
        out.append("- [ ] 待填：离线路线能否全程跟完；live 路线需要什么账号/密钥/预算")
        out.append("")
        self.test_count = len(test_files)
        self.secret_stats = secret_stats
        self.net_stats = net_stats
        self.real_env = real_env
        return out

    # ---- 7. 风险清单
    def section_risks(self, chapters, pairs) -> list:
        out = ["## 7. 风险清单（待填模板）", ""]
        out.append("自动线索（脚本静态扫描，仅供人工核实，不作结论）：")
        hints = []
        by_lang = Counter(lang for _, lang, _, _ in chapters)
        if by_lang.get("zh", 0) == 0:
            hints.append("无 zh 章节源稿 → 翻译/改写工时风险")
        incomplete = [f"{root}/{ch}" for (root, ch), d in sorted(pairs.items())
                      if not (d["start"] and d["end"])]
        if incomplete:
            hints.append(f"start/end 缺一侧 {len(incomplete)} 组："
                         + "、".join(incomplete[:10]))
        if getattr(self, "flag_totals", Counter()).get("live", 0):
            hints.append(f"源稿含 --live 旗标 {self.flag_totals['live']} 次"
                         " → 真实调用/账号/费用边界需确认")
        if getattr(self, "real_env", []):
            hints.append(f"存在非模板 .env {len(self.real_env)} 个 → 密钥入画风险")
        if getattr(self, "third_party", []):
            hints.append("疑似第三方库：" + "、".join(self.third_party[:10])
                         + " → 安装/版本/离线可用性需确认")
        if getattr(self, "test_count", 0) == 0:
            hints.append("未发现 tests → 离线可跑性无自动证据")
        out.extend(f"- ⚠️ {h}" for h in hints)
        if not hints:
            out.append("- （无自动线索命中，仍须人工逐项核）")
        out.append("")
        out.append("人工核查（对齐 roles/repo-scout.md 五部分，逐项勾选并附证据路径）：")
        out.append("")
        checklist = [
            "结构：章节/小节清单与 start/end 齐全性逐章核过；正式源稿与试读/旧版已区分",
            "结构：README/路线图宣称与目录实查一致，不一致已逐条点名",
            "语言：中文源稿状态明确（有/无/部分）；无则翻译/改写量与工时影响已量化",
            "语言：代码语言与版本要求明确，学员环境可达",
            "代码路线：每章 script/replay/live 分布有结论，离线路线可全程跟完（或替代演示方案）",
            "代码路线：付费账号/API 密钥/特殊硬件/真实账号登录需求已列明",
            "离线可跑性：tests 已隔离真跑（run-sandboxed），通过数/失败项与源稿一致",
            "离线可跑性：每章代表性演示已真跑，空壳/原样问句/目录要求等跟做坑已列",
            "风险：账号/后端标注边界（演示用什么后端、如何如实标注）",
            "风险：密钥或个人信息入画风险（.env、录制文件、trace 中的真实数据）",
            "风险：硬件依赖（芯片/内存/GPU/外设）",
            "风险：版权/导流合规（源稿与代码授权、引流私域的平台规则）",
            "风险：与既有课程内容重复或前置依赖（跨课前置关系）",
            "风险：仓库维护状态（最近提交/tag 与书版本对应关系）",
        ]
        out.extend(f"- [ ] {item}" for item in checklist)
        out.append("")
        out.append("### 进阶段1前需用户裁决（待填）")
        out.append("")
        out.append("- [ ] 无中文稿怎么办（如适用）：翻译/改写排期与工时")
        out.append("- [ ] 硬件/账号条件：学员与演示环境是否满足")
        out.append("- [ ] 归类与优先级建议：本课在课程队列中的位置")
        out.append("- [ ] 阻塞级风险（如有）：离线跟不完/源稿缺失——升级用户，不带病进阶段1")
        out.append("")
        return out

    def render(self, source_desc: str) -> str:
        chapters = self.chapter_sources()
        pairs = self.start_end()
        lines = [
            "# scout-report（仓库勘察骨架）",
            "",
            f"- 来源：{source_desc}",
            f"- 扫描根目录：`{self.root}`",
            f"- 生成时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}",
            "- 生成方式：`scout.py` 只读静态扫描，**未运行仓库代码**；"
            "本文件是骨架，结论与真跑证据由勘察 agent 填写（见 roles/repo-scout.md）。",
        ]
        lines.extend(git_info(self.root))
        lines.append("")
        lines.extend(self.section_structure())
        lines.extend(self.section_chapters(chapters))
        lines.extend(self.section_start_end(pairs))
        lines.extend(self.section_modes(chapters))
        lines.extend(self.section_deps())
        lines.extend(self.section_offline())
        lines.extend(self.section_risks(chapters, pairs))
        self.chapters = chapters
        self.pairs = pairs
        return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 入口

def resolve_source(source: str, clone_dir: str | None, keep_clone: bool):
    """返回 (root Path, source_desc, cleanup_dir or None)。本地优先。"""
    local = Path(source).expanduser()
    bare = False
    if local.exists():
        if not local.is_dir():
            raise SystemExit(f"错误：本地路径不是目录：{source}")
        # 裸仓库（bare repo）没有工作区，直接扫只会扫到 git 内部文件，
        # 须走克隆分支；普通本地目录本地优先。
        bare = (local / "HEAD").is_file() and (local / "objects").is_dir() \
            and (local / "refs").is_dir() and not (local / ".git").exists()
        if not bare:
            return local.resolve(), f"本地路径 `{source}`（本地优先，未克隆）", None
    if not bare and not is_url(source):
        raise SystemExit(f"错误：路径不存在且不像 URL：{source}")
    if shutil.which("git") is None:
        raise SystemExit("错误：需要 git 才能克隆 URL，但未找到 git")
    cleanup = None
    if clone_dir:
        dest = Path(clone_dir).expanduser()
        if dest.exists() and any(dest.iterdir()):
            raise SystemExit(f"错误：--clone-dir 已存在且非空：{clone_dir}")
        dest.parent.mkdir(parents=True, exist_ok=True)
    else:
        dest = Path(tempfile.mkdtemp(prefix="scout-clone-"))
        cleanup = None if keep_clone else dest
    print(f"克隆 {source} -> {dest} (git clone --depth 1) …", file=sys.stderr)
    r = subprocess.run(["git", "clone", "--depth", "1", source, str(dest)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
        raise SystemExit(f"错误：git clone 失败：\n{r.stderr.strip()}")
    note = "临时克隆，扫描后删除" if cleanup else f"克隆保留在 `{dest}`"
    return dest.resolve(), f"URL `{source}`（{note}）", cleanup


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="RSI 阶段0 仓库勘察：只读扫描生成 scout-report.md 骨架")
    parser.add_argument("source", help="仓库本地路径或 URL（本地存在时优先用本地）")
    parser.add_argument("-o", "--output", default="scout-report.md",
                        help="输出路径（默认 ./scout-report.md）")
    parser.add_argument("--clone-dir", default=None,
                        help="URL 克隆到的指定目录（默认临时目录）")
    parser.add_argument("--keep-clone", action="store_true",
                        help="保留临时克隆（默认扫描后删除）")
    args = parser.parse_args(argv)

    root, source_desc, cleanup = resolve_source(
        args.source, args.clone_dir, args.keep_clone)
    try:
        scout = Scout(root)
        report = scout.render(source_desc)
    finally:
        if cleanup is not None:
            shutil.rmtree(cleanup, ignore_errors=True)

    out_path = Path(args.output).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")

    by_lang = Counter(lang for _, lang, _, _ in scout.chapters)
    pairs = scout.pairs
    both = sum(1 for d in pairs.values() if d["start"] and d["end"])
    modes = scout.mode_totals
    print(f"scout 完成：{out_path.resolve()}")
    print(f"  chapter.md {len(scout.chapters)} 份"
          f"（zh {by_lang.get('zh', 0)} / en {by_lang.get('en', 0)}"
          f" / 未判定 {by_lang.get('unknown', 0)}）")
    print(f"  start/end {len(pairs)} 组（两侧齐全 {both}，缺一侧 {len(pairs) - both}）")
    print(f"  script/replay/live 词频 "
          f"{modes.get('script', 0)}/{modes.get('replay', 0)}/{modes.get('live', 0)}"
          f"（旗标 --replay {scout.flag_totals.get('replay', 0)}"
          f" / --live {scout.flag_totals.get('live', 0)}）")
    print(f"  tests {scout.test_count} 个；疑似第三方 Python 库 "
          f"{len(scout.third_party)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
