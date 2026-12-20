"""safety-scan：安全红线强制扫描（CI 用）。

设计意图（git-workflow.md §5）：软删除红线不是文档承诺，是 CI 强制。
任何人写了真删代码 / 硬编码凭证 / 提交了敏感文件，本脚本退出非零，PR 合不进去。

用法:
    python scripts/safety_scan.py          # 扫描全代码库
    退出码 0 = 通过；1 = 发现红线违规（打印明细）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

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
    "*.db-wal",  # WAL 临时文件
    "*.db-shm",
    ".env",  # 环境变量（含密钥）
    "credentials*",  # 凭证目录/文件
    "id_rsa",  # SSH 私钥
]

# 白名单：这些路径下的匹配不算违规（测试夹具/文档示例/本脚本自身）
WHITELIST_PATH_PATTERNS = [
    r"scripts/safety_scan\.py$",  # 本脚本含检测模式字符串
    r"tests/.*safety",  # 安全测试夹具
    r"docs/.*\.md$",  # 文档示例
    r"CONTRIBUTING\.md$",
    r"git-workflow\.md$",
]

# 允许真删的例外路径：仅测试临时目录操作可豁免（但需显式标注）
# 默认不豁免——任何 os.remove/shutil.rmtree 都报违规，由开发者改用 core.safety


def _is_whitelisted(rel_path: str) -> bool:
    return any(re.search(pat, rel_path) for pat in WHITELIST_PATH_PATTERNS)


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
        for lineno, line in enumerate(text.splitlines(), 1):
            # 跳过注释行（# 开头）——注释里的示例不算违规
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pat, desc in FORBIDDEN_DELETE_PATTERNS + FORBIDDEN_SECRET_PATTERNS:
                if re.search(pat, line):
                    violations.append((rel, lineno, desc, stripped[:80]))
    return violations


def scan_forbidden_files(root: Path) -> list[str]:
    """扫描是否提交了敏感文件（gitignore 覆盖物）。"""
    found = []
    for glob_pat in FORBIDDEN_FILE_GLOBS:
        for pf in root.glob(f"**/{glob_pat}"):
            if ".git" in pf.parts:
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

    # 架构警告：删除函数调用位置（提示，不阻断）
    warns = scan_deleted_paths_callers(root)
    if warns:
        print("\n⚠ 架构提示（删除函数应集中在 core/safety，以下位置请确认）:")
        for rel, lineno, snippet in warns:
            print(f"  {rel}:{lineno}  > {snippet}")

    print("\n" + "=" * 60)
    if violations or forbidden_files:
        print("结果：✗ 失败（存在红线违规，PR 不可合并）")
        return 1
    print("结果：✓ 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
