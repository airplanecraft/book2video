#!/usr/bin/env python3
"""讲义命令可执行性检查（RSI P0-7：学生可执行性 = 讲义命令抽取真跑）。

从同步讲义 Markdown 抽取 bash/sh 代码块中的命令，分类后在
<sandbox-runner> 沙箱（无网络、只读输入）中按讲义顺序
真跑一遍，输出覆盖率报告：总命令 / 抽取 / 执行 / 跳过及原因。

安全规则（硬性）：
- 危险命令（rm/sudo/curl/wget/chmod/dd/重定向写绝对路径/包安装等）
  一律跳过并标注原因，永不执行；
- 占位符路径、交互式 REPL 行、Windows-only 命令跳过并标注；
- 所有真跑只进沙箱，不在本机直接执行讲义命令。

用法：
  python3 scripts/handout_check.py <讲义.md> [--workdir <本章start目录>]
      [--timeout 60] [--json <报告.json>] [--dry-run]

退出码：0=执行命令全部成功；1=有执行失败；2=用法/文件错误。
跳过不算通过：覆盖率低时须在验收报告中说明，不能以「跳过」冒充跟做成功。
"""
import os
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "terminal"}
WIN_LANGS = {"powershell", "ps1", "bat", "cmd"}

# 危险：命中即跳过（词边界匹配命令名或危险结构）
DANGEROUS = [
    (r"(^|[;&|]\s*)(sudo|su)\b", "提权命令 sudo/su"),
    (r"(^|[;&|]\s*)(rm|rmdir|shred|dd|mkfs\w*|fdisk|parted)\b", "删除/磁盘危险命令"),
    (r"(^|[;&|]\s*)(curl|wget|nc|netcat|ssh|scp|sftp|ftp|telnet)\b", "网络命令（沙箱无网络且防外联）"),
    (r"(^|[;&|]\s*)(chmod|chown|chgrp|kill|killall|pkill|shutdown|reboot|halt|poweroff)\b", "权限/进程/系统危险命令"),
    (r"(^|[;&|]\s*)(apt|apt-get|yum|dnf|brew|pacman|snap)\b", "系统包安装"),
    (r"\bpip3?\s+install\b|\bnpm\s+(install|i)\b|\byarn\s+add\b|\bpnpm\s+add\b", "依赖安装（改环境）"),
    (r"\bgit\s+(clone|push|pull|fetch|reset|clean|checkout)\b", "git 网络/改工作区命令"),
    (r"(^|[;&|]\s*)(eval|exec|source)\b|^\.\s", "eval/source 动态执行"),
    (r">>?\s*(/|~|\$HOME)", "重定向写绝对/家目录路径"),
    (r"\|\s*(sudo\s+)?(bash|sh|zsh)\b", "管道喂 shell"),
    (r"\$\(|\`", "命令替换（无法静态确认安全性）"),
]
PLACEHOLDER = [
    (r"<[^>]+>", "含 <...> 占位符，需学生替换"),
    (r"full/path/to|path/to/|your[-_]|XXX|TODO", "含示例占位路径，需学生替换为真实路径"),
]
INTERACTIVE = [
    (r"^(python3?(\.\d+)?|py(\s+-3\.\d+)?|node|irb|ruby)$", "交互式 REPL 启动行（无脚本参数）"),
    (r"^(exit\(\)|quit\(\)|print\(|>>>|\.\.\.)", "REPL 内输入行，非终端命令"),
    (r"^(vim|vi|nano|emacs|less|more|top|htop|read)\b", "交互式程序"),
]
WINDOWS_ONLY = [
    (r"^py\s+-3\.\d+\b", "Windows py 启动器，本机沙箱无此命令"),
    (r"^(dir|cls|copy|move|del|type)\b", "Windows cmd 命令"),
]


def extract(md_text):
    """返回 (命令列表, 代码块统计)。命令 = dict(cmd, line, lang)。"""
    cmds, blocks, shell_blocks = [], 0, 0
    in_fence, lang, buf = False, "", []
    lines = md_text.splitlines()
    for i, raw in enumerate(lines, 1):
        m = re.match(r"^\s*```(\S*)\s*$", raw)
        if m and not in_fence:
            in_fence, lang, buf = True, m.group(1).lower(), []
            blocks += 1
            continue
        if m and in_fence:
            in_fence = False
            if lang in SHELL_LANGS or lang in WIN_LANGS:
                shell_blocks += 1
                # 合并续行
                joined, pending = [], ""
                for ln_no, text in buf:
                    t = text.rstrip()
                    if t.endswith("\\"):
                        pending += t[:-1] + " "
                        continue
                    joined.append((ln_no, pending + t))
                    pending = ""
                if pending:
                    joined.append((buf[-1][0] if buf else i, pending))
                for ln_no, text in joined:
                    cmd = text.strip()
                    cmd = re.sub(r"^\$\s+", "", cmd)  # 去提示符
                    if not cmd or cmd.startswith("#"):
                        continue
                    # 去行尾注释（空格+#，且不在引号内——讲义命令足够简单）
                    if " #" in cmd and cmd.count('"') % 2 == 0 and cmd.count("'") % 2 == 0:
                        cmd = cmd.split(" #", 1)[0].rstrip()
                    if cmd:
                        cmds.append({"cmd": cmd, "line": ln_no, "lang": lang})
            continue
        if in_fence:
            buf.append((i, raw))
    return cmds, {"fenced_blocks": blocks, "shell_blocks": shell_blocks}


def classify(item):
    """返回 (可执行 bool, 跳过原因)。"""
    cmd, lang = item["cmd"], item["lang"]
    if lang in WIN_LANGS:
        return False, f"{lang} 代码块（Windows 命令，沙箱不执行）"
    for pat, why in DANGEROUS:
        if re.search(pat, cmd):
            return False, f"危险命令跳过：{why}"
    for pat, why in PLACEHOLDER:
        if re.search(pat, cmd):
            return False, f"占位符跳过：{why}"
    for pat, why in INTERACTIVE:
        if re.search(pat, cmd):
            return False, f"交互行跳过：{why}"
    for pat, why in WINDOWS_ONLY:
        if re.search(pat, cmd):
            return False, f"平台跳过：{why}"
    return True, ""


def run_sandboxed(todo, workdir, timeout):
    """todo: 去重后可执行命令（保持讲义顺序）。同一 bash 进程顺序执行，
    cd 等状态在命令间保留。每条用 timeout 包裹，标记退出码。"""
    results = {}
    if not todo:
        return results
    with tempfile.TemporaryDirectory(prefix="handout-check-") as td:
        td = Path(td)
        script = td / "run.sh"
        outdir = td / "out"
        outdir.mkdir()
        body = ["#!/bin/bash", "set +e"]
        if workdir:
            body.append(f"cd {shlex_quote(str(workdir))} || exit 97")
        else:
            body.append(f"cd {shlex_quote(str(outdir))} || exit 97")
        for idx, item in enumerate(todo):
            body.append(f"echo \"__HC_BEGIN__ {idx}\"")
            body.append(f"timeout 15 bash -c {shlex_quote(item['cmd'])} 2>&1")
            body.append(f"echo \"__HC_END__ {idx} $?\"")
        script.write_text("\n".join(body) + "\n", encoding="utf-8")
        args = [os.environ.get("RSI_SANDBOX","run-sandboxed"), "--input", str(script),
                "--output", str(outdir) + "/"]
        if workdir:
            args += ["--input", str(workdir)]
        args += ["--", "bash", str(script)]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            out = proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            out += f"\n[handout_check] 沙箱整体超时 {timeout}s"
        # 解析标记
        cur, buf = None, []
        for line in out.splitlines():
            m = re.match(r"__HC_BEGIN__ (\d+)$", line)
            if m:
                cur, buf = int(m.group(1)), []
                continue
            m = re.match(r"__HC_END__ (\d+) (\d+)$", line)
            if m and cur is not None:
                idx, code = int(m.group(1)), int(m.group(2))
                results[todo[idx]["cmd"]] = {
                    "exit": code, "ok": code == 0,
                    "output": "\n".join(buf).strip()[:500],
                }
                cur = None
                continue
            if cur is not None:
                buf.append(line)
        for item in todo:
            if item["cmd"] not in results:
                results[item["cmd"]] = {"exit": None, "ok": False,
                                        "output": "未执行到（沙箱中断/超时）"}
    return results


def shlex_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def main():
    ap = argparse.ArgumentParser(description="讲义 bash 命令抽取 + 沙箱真跑覆盖率报告")
    ap.add_argument("handout", help="同步讲义 Markdown 路径")
    ap.add_argument("--workdir", help="本章 start 目录（只读挂入沙箱，命令在此目录顺序执行）")
    ap.add_argument("--timeout", type=int, default=60, help="沙箱整体超时秒数（默认60）")
    ap.add_argument("--json", help="同时写 JSON 报告到该路径")
    ap.add_argument("--dry-run", action="store_true", help="只抽取分类，不执行")
    ap.add_argument("--prefix", help="学生命令前缀替换：把命令开头的 python 换成该前缀"
                    "（如 python3.12；讲义明示换前缀时用，报告中标注）")
    a = ap.parse_args()

    path = Path(a.handout)
    if not path.is_file():
        print(f"错误：讲义不存在 {path}", file=sys.stderr)
        return 2
    workdir = Path(a.workdir).resolve() if a.workdir else None
    if workdir and not workdir.is_dir():
        print(f"错误：--workdir 不存在 {workdir}", file=sys.stderr)
        return 2

    cmds, stats = extract(path.read_text(encoding="utf-8"))
    if a.prefix:  # 讲义约定「python 换成你的前缀」：按学生前缀真跑，原文保留在报告
        for c in cmds:
            c["orig"] = c["cmd"]
            c["cmd"] = re.sub(r"^python(?=\s|$)", a.prefix, c["cmd"])
    total = len(cmds)
    # 去重（保序）：同一命令讲义多处出现只真跑一次，重复数单列
    seen, unique = {}, []
    for c in cmds:
        if c["cmd"] in seen:
            seen[c["cmd"]]["dup"] += 1
        else:
            item = dict(c, dup=0)
            seen[c["cmd"]] = item
            unique.append(item)
    for item in unique:
        item["executable"], item["skip_reason"] = classify(item)
    todo = [i for i in unique if i["executable"]]
    skipped = [i for i in unique if not i["executable"]]

    results = {} if a.dry_run else run_sandboxed(todo, workdir, a.timeout)
    executed = 0 if a.dry_run else len(todo)
    failed = [i for i in todo if not a.dry_run and not results.get(i["cmd"], {}).get("ok")]

    print(f"# handout_check 覆盖率报告")
    print(f"讲义: {path}")
    print(f"workdir: {workdir or '(无，沙箱空目录——需代码文件的命令会失败，属实报告)'}")
    if a.prefix:
        print(f"命令前缀: python → {a.prefix}（按讲义约定替换）")
    print(f"代码块: 共 {stats['fenced_blocks']} 个，其中 shell 类 {stats['shell_blocks']} 个")
    print(f"总命令: {total}（shell 代码块命令行）")
    print(f"抽取: {len(unique)} 条去重命令（重复出现 {total - len(unique)} 次只跑一次）")
    print(f"执行: {executed} 条（沙箱顺序真跑）" + ("（--dry-run 未执行）" if a.dry_run else ""))
    print(f"跳过: {len(skipped)} 条（见下，跳过≠通过）")
    if unique:
        print(f"覆盖率: 执行/抽取 = {executed}/{len(unique)} = {executed/len(unique):.0%}"
              f"；执行/总命令 = {executed}/{total} = {executed/total:.0%}" if total else "")
    print()
    for item in unique:
        loc = f"L{item['line']}"
        dup = f" ×{item['dup']+1}" if item["dup"] else ""
        if not item["executable"]:
            print(f"[跳过] {loc} `{item['cmd']}`{dup} — {item['skip_reason']}")
        elif a.dry_run:
            print(f"[待跑] {loc} `{item['cmd']}`{dup}")
        else:
            r = results.get(item["cmd"], {})
            mark = "通过" if r.get("ok") else "失败"
            print(f"[{mark}] {loc} `{item['cmd']}`{dup} exit={r.get('exit')}")
            if r.get("output"):
                for ln in r["output"].splitlines()[:6]:
                    print(f"       | {ln}")
    if failed:
        print(f"\n结论: {len(failed)} 条执行失败 → 学生跟做 P0（须改讲义/代码后复跑）")
    elif a.dry_run:
        print("\n结论: dry-run，未真跑，不构成可执行性证据")
    else:
        print(f"\n结论: 执行 {executed} 条全部通过；跳过 {len(skipped)} 条须在验收中逐条说明")

    if a.json:
        report = {
            "handout": str(path), "workdir": str(workdir) if workdir else None,
            "total": total, "extracted": len(unique), "executed": executed,
            "skipped": len(skipped), "failed": len(failed),
            "coverage_extracted": (executed / len(unique)) if unique else None,
            "items": [{**{k: i[k] for k in ("cmd", "line", "lang", "dup", "executable", "skip_reason")},
                       "result": results.get(i["cmd"])} for i in unique],
        }
        Path(a.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON 报告: {a.json}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
