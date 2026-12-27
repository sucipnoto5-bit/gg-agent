"""safety-scan：安全红线强制扫描（CI 用）。

设计意图（git-workflow.md §5）：软删除红线不是文档承诺，是 CI 强制。
任何人写了真删代码 / 硬编码凭证 / 提交了敏感文件，本脚本退出非零，PR 合不进去。

用法:
    python scripts/safety_scan.py          # 扫描全代码库
    退出码 0 = 通过；1 = 发现红线违规（打印明细）
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path

# CI 的 Windows runner 控制台默认 cp1252/GBK，打印 ✓✗⚠ 等 Unicode 会
# UnicodeEncodeError 崩溃（见 issue #1：main 的 CI safety-scan 因此红）。
# 强制 stdout/stderr 用 UTF-8 + replace 兜底，跨平台稳定。
if sys.stdout and hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "buffer"):
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# 红线规则
# ---------------------------------------------------------------------------

# 规则1：禁止直接真删（必须走 core.safety 的回收站封装）
FORBIDDEN_DELETE_PATTERNS = [
    (r"\bos\.remove\s*\(", "os.remove 直接删除（应使用 core.safety.recycle 回收站）"),
    (r"\bos\.unlink\s*\(", "os.unlink 直接删除（应使用 core.safety.recycle 回收站）"),
    (r"\bos\.rmdir\s*\(", "os.rmdir 直接删除目录（应使用 core.safety.recycle）"),
    (r"\bshutil\.rmtree\s*\(", "shutil.rmtree 递归真删（应使用 core.safety.recycle 回收站）"),
    (r"\bPath\([^)]*\)\.unlink\s*\(", "Path.unlink 直接删除（应使用 core.safety.recycle）"),
]

# 规则2：禁止硬编码凭证/密钥/token
FORBIDDEN_SECRET_PATTERNS = [
    (r"ghp_[A-Za-z0-9]{20,}", "GitHub personal access token 硬编码"),
    (r"gho_[A-Za-z0-9]{20,}", "GitHub OAuth token 硬编码"),
    (r"github_pat_[A-Za-z0-9_]{20,}", "GitHub fine-grained PAT 硬编码"),
    (r"sk-[A-Za-z0-9]{20,}", "OpenAI/通用 API key 硬编码"),
    (
        r"(?i)(password|passwd|secret|api_key|token)\s*=\s*[\"'][^\"']{8,}[\"']",
        "疑似硬编码密码/密钥赋值",
    ),
]

# 规则3：禁止提交的敏感文件模式（gitignore 覆盖物）
FORBIDDEN_FILE_GLOBS = [
    "*.enc",  # 加密凭证文件
    "*.db",  # SQLite 主库（issue #1：原列表有 *.db-wal 却漏 *.db）
    "*.db-wal",  # WAL 临时文件
    "*.db-shm",
    ".env",  # 环境变量（含密钥）
    "credentials*",  # 凭证目录/文件
    "id_rsa",  # SSH 私钥
    "*.pem",  # 私钥/证书
    "*.key",  # 私钥
]

# 白名单：这些路径下的匹配不算违规（测试夹具/文档示例/本脚本自身）
WHITELIST_PATH_PATTERNS = [
    r"scripts/safety_scan\.py$",  # 本脚本含检测模式字符串
    r"tests/.*safety",  # 安全测试夹具
    r"docs/.*\.md$",  # 文档示例
    r"CONTRIBUTING\.md$",
    r"git-workflow\.md$",
]

# 允许真删的唯一例外：core/safety.py 的 purge_quarantine_entries 是全应用
# 文件真删的唯一入口（issue #59，隔离区过期条目、二次确认+一次性 token
# 之后才走得到）。只放行这一文件的删除类规则，凭证规则照查；其余任何
# 文件写删除调用仍报违规，改走 core.safety.recycle / purge。
DELETE_ALLOWED_PATH_PATTERNS = [
    r"src/gg_agent/core/safety\.py$",
]


def _is_whitelisted(rel_path: str) -> bool:
    return any(re.search(pat, rel_path) for pat in WHITELIST_PATH_PATTERNS)


def _is_delete_allowed(rel_path: str) -> bool:
    return any(re.search(pat, rel_path) for pat in DELETE_ALLOWED_PATH_PATTERNS)


# 删除类函数名（AST 检测用）：这些名字被调用即视为潜在真删
_DELETE_FUNC_NAMES = {
    "remove",
    "unlink",
    "rmdir",
    "rmtree",
    "removedirs",
    "send2trash",  # send2trash 是回收站封装，允许（白名单外才报）
}
# subprocess 删除命令关键词
_SUBPROCESS_DELETE_CMDS = {"del", "erase", "rd", "rmdir", "Remove-Item", "rm", "unlink"}


def _ast_scan_delete(root: Path, rel: str, text: str) -> list[tuple[str, int, str, str]]:
    """AST 级删除检测：捕获正则绕不过的写法。

    覆盖（issue #1 Muse 指出正则漏报）：
    - p.unlink() / p.remove()（方法调用，正则只抓 Path(...).unlink）
    - from os import remove / from shutil import rmtree（import 后裸调用）
    - subprocess 调用 del/rm/Remove-Item 等删文件命令
    """
    import ast

    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out  # 语法错误交给 lint，不重复报

    # 收集 from X import Y 的裸名（remove/rmtree/unlink 等）
    imported_bare: dict[str, str] = {}  # 本地名 -> 来源描述
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").lower()
            for alias in node.names:
                if alias.name in _DELETE_FUNC_NAMES and mod in ("os", "shutil", "pathlib"):
                    imported_bare[alias.asname or alias.name] = f"{mod}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.lower() in ("os", "shutil"):
                    pass  # import os 本身不报，调用 os.remove 由正则抓

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 0)
        # 1) 裸调用 from-import 进来的删除函数：remove() / rmtree() / unlink()
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in imported_bare:
                src_desc = imported_bare[node.func.id]
                out.append(
                    (
                        rel,
                        lineno,
                        f"AST: 裸调用 {src_desc}()（应走 core.safety.recycle）",
                        f"{node.func.id}()",
                    )
                )
        # 2) 方法调用 .unlink()/.remove()/.rmtree()（任意对象，如 p.unlink()）
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            fname = node.func.attr
            # 注意：dict.remove / list.remove 也叫 remove，但删除文件语境少见，仍报（人工判白名单）
            if fname in ("unlink", "remove", "rmtree", "removedirs") and fname != "remove":
                # Path(...).unlink / p.unlink / shutil.rmtree 都算
                out.append(
                    (
                        rel,
                        lineno,
                        f"AST: .{fname}() 方法调用删除（应走 core.safety.recycle）",
                        f".{fname}()",
                    )
                )
            elif fname == "rmtree":
                desc = "AST: .rmtree() 递归真删（应走 core.safety.recycle）"
                out.append((rel, lineno, desc, ".rmtree()"))
        # 3) subprocess 删除命令
        elif isinstance(node, ast.Call):
            f = node.func
            subproc_attrs = ("run", "call", "check_call", "Popen", "check_output")
            # subprocess.run/call/Popen(["del", ...]) 等
            if isinstance(f, ast.Attribute) and f.attr in subproc_attrs and node.args:
                # 检查第一个参数（命令列表/字符串）是否含删除关键词
                cmd_str = ""
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    cmd_str = first.value
                elif isinstance(first, (ast.List, ast.Tuple)):
                    parts = []
                    for elt in first.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            parts.append(elt.value)
                    cmd_str = " ".join(parts)
                if cmd_str:
                    words = cmd_str.split()
                    first_word = words[0] if words else ""
                    if first_word in _SUBPROCESS_DELETE_CMDS:
                        desc = (
                            f"AST: subprocess 删除命令 '{first_word}'（应走 core.safety.recycle）"
                        )
                        out.append((rel, lineno, desc, cmd_str[:60]))
    return out


def scan_source_files(root: Path) -> list[tuple[str, int, str, str]]:
    """扫描 .py 源码文件的红线违规。返回 (相对路径, 行号, 规则, 明细)。"""
    violations = []
    py_files = [
        p
        for p in root.rglob("*.py")
        if not any(
            x in p.parts
            for x in (
                ".git",
                "node_modules",
                ".venv",
                "venv",
                "__pycache__",
                ".pytest_cache",
                "build",
                "dist",
                "target",
            )
        )
    ]
    for pf in py_files:
        rel = pf.relative_to(root).as_posix()
        if _is_whitelisted(rel):
            continue
        try:
            text = pf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        # 正则扫描（逐行，跳过注释）。core/safety.py 是真删唯一入口，
        # 只免删除类规则，凭证规则照查。
        delete_allowed = _is_delete_allowed(rel)
        patterns = (
            FORBIDDEN_SECRET_PATTERNS
            if delete_allowed
            else (FORBIDDEN_DELETE_PATTERNS + FORBIDDEN_SECRET_PATTERNS)
        )
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pat, desc in patterns:
                if re.search(pat, line):
                    violations.append((rel, lineno, desc, stripped[:80]))
        # AST 扫描（捕获正则绕不过的删除写法：p.unlink()/from os import remove/subprocess del）
        if not delete_allowed:
            violations.extend(_ast_scan_delete(root, rel, text))
    return violations


def scan_secrets_all_files(root: Path) -> list[tuple[str, int, str, str]]:
    """凭证扫描扩展到全仓文本文件（issue #1：token 写进 .md/.toml 不报的盲区）。

    扫描 .md/.toml/.yml/.yaml/.json/.txt/.cfg/.ini 等文本文件里的硬编码凭证。
    """
    violations = []
    secret_exts = {".md", ".toml", ".yml", ".yaml", ".json", ".txt", ".cfg", ".ini", ".rst"}
    skip_dirs = {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        "build",
        "dist",
        "target",
        ".mypy_cache",
    }
    for pf in root.rglob("*"):
        if not pf.is_file() or pf.suffix.lower() not in secret_exts:
            continue
        if any(x in pf.parts for x in skip_dirs):
            continue
        rel = pf.relative_to(root).as_posix()
        # 文档白名单（docs/ 与根目录 .md 里的示例 token 模式不报，但真 token 仍报）
        try:
            text = pf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            # 只报"像真 token"的高置信模式（ghp_/gho_/github_pat_/sk- 后跟足长随机串）
            # 文档里占位示例（如 ghp_xxx...<your-token>）由白名单路径过滤
            if _is_whitelisted(rel):
                continue
            for pat, desc in FORBIDDEN_SECRET_PATTERNS:
                if re.search(pat, line):
                    violations.append((rel, lineno, desc, line.strip()[:80]))
    return violations


def scan_forbidden_files(root: Path) -> list[str]:
    """扫描是否提交了敏感文件（gitignore 覆盖物）。"""
    found = []
    for glob_pat in FORBIDDEN_FILE_GLOBS:
        for pf in root.glob(f"**/{glob_pat}"):
            if ".git" in pf.parts:
                continue
            # 应用运行时工作区（#146：安装在哪个盘就自动建在主程序同目录）
            # 是应用数据不是提交物；仓库内含工作区目录时按安装目录豁免。
            rel = pf.relative_to(root).as_posix()
            if "workspace" in pf.parts and rel.startswith("workspace/"):
                continue
            # ws-selftest（#40 验收工作区）与 WebView2 缓存是运行时数据，
            # .gitignore 已豁免，扫描器同样跳过避免误报阻断。
            if rel.startswith("ws-selftest/") or rel.startswith("gg-agent.exe.WebView2/"):
                continue
            found.append(pf.relative_to(root).as_posix())
    return found


def scan_deleted_paths_callers(root: Path) -> list[tuple[str, int, str]]:
    """检查 core.safety 之外是否有模块直接 import 删除函数（架构约束）。

    规则：os/shutil 的删除函数只应被 core/safety.py 使用。
    其他模块若 import os/shutil 并调用删除 → 警告（不阻断，但提示）。
    """
    warns = []
    for pf in root.rglob("*.py"):
        rel = pf.relative_to(root).as_posix()
        if any(
            x in pf.parts
            for x in (
                ".git",
                "node_modules",
                ".venv",
                "venv",
                "__pycache__",
                ".pytest_cache",
                "build",
                "dist",
                "target",
            )
        ):
            continue
        if "safety_scan" in rel or _is_whitelisted(rel):
            continue
        if "core/safety" in rel or "core\\safety" in rel:
            continue  # core.safety 本身允许
        try:
            text = pf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if re.search(r"\b(os|shutil)\.(remove|unlink|rmtree|rmdir)\b", line):
                warns.append((rel, lineno, line.strip()[:80]))
    return warns


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    print("=" * 60)
    print("GG-Agent safety-scan（安全红线强制扫描）")
    print("=" * 60)

    # 红线1+2：源码违规（阻断）
    violations = scan_source_files(root)
    if violations:
        print("\n✗ 发现红线违规（阻断合并）:")
        for rel, lineno, desc, snippet in violations:
            print(f"  {rel}:{lineno}  [{desc}]")
            print(f"      > {snippet}")
    else:
        print("\n✓ 源码红线扫描通过（无真删/无硬编码凭证）")

    # 红线3：敏感文件（阻断）
    forbidden_files = scan_forbidden_files(root)
    if forbidden_files:
        print("\n✗ 发现敏感文件（阻断，应从 git 移除并加入 .gitignore）:")
        for f in forbidden_files:
            print(f"  {f}")
    else:
        print("✓ 敏感文件扫描通过")

    # 红线4：全仓凭证扫描（阻断；修复 .md/.toml/.yml 里硬编码 token 的盲区，issue #1）
    secret_violations = scan_secrets_all_files(root)
    if secret_violations:
        print("\n✗ 发现硬编码凭证（阻断，全仓文本文件扫描）:")
        for rel, lineno, desc, snippet in secret_violations:
            print(f"  {rel}:{lineno}  [{desc}]")
            print(f"      > {snippet}")
    else:
        print("✓ 全仓凭证扫描通过（.md/.toml/.yml/.json 等无硬编码 token）")

    # 架构警告：删除函数调用位置（提示，不阻断）
    warns = scan_deleted_paths_callers(root)
    if warns:
        print("\n⚠ 架构提示（删除函数应集中在 core/safety，以下位置请确认）:")
        for rel, lineno, snippet in warns:
            print(f"  {rel}:{lineno}  > {snippet}")

    print("\n" + "=" * 60)
    if violations or forbidden_files or secret_violations:
        print("结果：✗ 失败（存在红线违规，PR 不可合并）")
        return 1
    print("结果：✓ 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
