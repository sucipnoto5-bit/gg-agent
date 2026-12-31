"""把 Python 侧车打成 Tauri externalBin 单文件可执行程序（issue #91）。

选型：PyInstaller --onefile + Tauri bundle.externalBin。
- externalBin 是 Tauri 官方 sidecar 机制：构建时按 target triple
  找 `binaries/<name>-<triple>[.exe]`，安装后落在主程序同目录，
  壳在 main.rs 里按 current_exe 同目录查找，不依赖 PATH 里的 Python。
- 不选 resources 塞源码+解释器：体积大、路径脆、杀软误报面更大。
- onefile 冷启动要解包到临时目录，慢几百毫秒级；换来的是单文件、
  安装包结构简单。真机若冷启动不可接受，再切 onedir+resources。

py7zr 默认进包（约 13MB 原生代码）——零外置依赖（Sato 2026-12-30
拍板），7z.exe/7z.dll/UnRAR.exe 也随包（assets/bin，--add-binary），
系统装没装 7-Zip/WinRAR 都不影响。调试时可 --without-py7zr 排除。

用法（仓库根目录）：
    uv run --with pyinstaller python scripts/build_sidecar.py [--without-py7zr]
产物：src-tauri/binaries/gg-agent-sidecar-<target-triple>[.exe]
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARIES = ROOT / "src-tauri" / "binaries"
NAME = "gg-agent-sidecar"
BUNDLED_BIN_NAMES = ("7z.exe", "7z.dll", "UnRAR.exe")


def verify_bin_manifest() -> None:
    """构建前核对随包二进制的 SHA256（assets/bin/SHA256SUMS.txt）。

    清单缺失或哈希不符直接失败——二进制被换过一个字节都不出包；
    7z.exe 与 7z.dll 必须成对同版本（混版本解压会崩）。
    """
    bin_dir = ROOT / "assets" / "bin"
    manifest = bin_dir / "SHA256SUMS.txt"
    if not manifest.is_file():
        raise SystemExit(f"缺 {manifest}：随包二进制必须有 SHA256 清单")
    seen: set[str] = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        expected, sep, name = line.partition(" ")
        name = name.strip()
        if not sep or not expected or not name or len(expected) != 64:
            raise SystemExit(f"{manifest} 格式不对：{line!r}（应为 SHA256<两个空格>文件名）")
        src = bin_dir / name
        if not src.is_file():
            raise SystemExit(f"{manifest} 列了 {name}，但 {src} 不存在")
        actual = hashlib.sha256(src.read_bytes()).hexdigest()
        if actual != expected.lower():
            raise SystemExit(f"{name} 哈希不符：清单 {expected}，实际 {actual}——出包前必须查清来源")
        seen.add(name)
    missing = [n for n in BUNDLED_BIN_NAMES if n not in seen]
    if missing:
        raise SystemExit(f"{manifest} 没覆盖随包必备文件：{', '.join(missing)}")


def target_triple() -> str:
    """优先问 rustc（Tauri 按这个命名找文件），没有就按平台拼。"""
    rustc = shutil.which("rustc")
    if rustc:
        out = subprocess.run([rustc, "-vV"], capture_output=True, text=True, check=True).stdout
        for line in out.splitlines():
            if line.startswith("host:"):
                return line.split(":", 1)[1].strip()
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    if sys.platform.startswith("win"):
        return f"{arch}-pc-windows-msvc"
    if sys.platform == "darwin":
        return f"{arch}-apple-darwin"
    return f"{arch}-unknown-linux-gnu"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--without-py7zr",
        action="store_true",
        help="不把 py7zr 冻进侧车（默认进包——零外置依赖，Sato 2026-12-30 拍板）",
    )
    parser.add_argument(
        "--add-data",
        action="append",
        dest="add_data",
        default=[],
        metavar="SRC;DEST_IN_BUNDLE",
        help="额外打包的数据目录，可多次给出（如 skills;skills）",
    )
    args = parser.parse_args()

    # 随包二进制先过哈希清单再出包；许可证原文随包（LGPL-2.1 / unRAR
    # 许可要求再分发时附带，落 _internal/docs/licenses）。
    verify_bin_manifest()

    triple = target_triple()
    exe_suffix = ".exe" if sys.platform.startswith("win") else ""
    out_name = f"{NAME}-{triple}{exe_suffix}"
    BINARIES.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--noconfirm",
        "--clean",
        "--name",
        out_name.removesuffix(exe_suffix),
        "--paths",
        str(ROOT / "src"),
        "--distpath",
        str(BINARIES),
        "--workpath",
        str(ROOT / "build" / "pyinstaller"),
        "--specpath",
        str(ROOT / "build" / "pyinstaller"),
        # 侧车是控制台程序：stdout 要报 GG_AGENT_PORT/TOKEN 三行，
        # Windows 上也不能 --windowed 把 stdout 吞掉；黑框由壳的
        # CREATE_NO_WINDOW 压住（main.rs）。
        "--console",
        # migrations 的动态 import 静态分析扫不到，必须显式收集；
        # 密码字典随包分发（assets/pwd_dict 见其 README）。
        "--collect-submodules",
        "gg_agent.core.migrations",
        "--add-data",
        f"{ROOT / 'assets' / 'pwd_dict'};assets/pwd_dict",
        "--add-data",
        f"{ROOT / 'docs' / 'licenses'};docs/licenses",
    ]
    if args.without_py7zr:
        # 明确排除：产物口径随构建机器漂移只在调试时用，发版一律带。
        cmd += ["--exclude-module", "py7zr"]
    else:
        cmd += ["--collect-all", "py7zr"]
    # 随包解压二进制（一体化模块，零外置依赖）：7z.exe+7z.dll+UnRAR.exe
    # 与侧车同目录（dest=. → PyInstaller 6 onedir 落 _internal），后端
    # 定位 discover_exe 随包目录最优先。
    for bin_name in BUNDLED_BIN_NAMES:
        src = ROOT / "assets" / "bin" / bin_name
        if src.is_file():
            cmd += ["--add-binary", f"{src};."]
    for data in args.add_data:
        cmd += ["--add-data", data]
    cmd.append(str(ROOT / "scripts" / "sidecar_entry.py"))

    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)
    artifact = BINARIES / out_name
    if not artifact.is_file():
        print(f"打包结束但产物不在 {artifact}", file=sys.stderr)
        return 1
    print(f"侧车产物：{artifact}（{artifact.stat().st_size / 1e6:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
