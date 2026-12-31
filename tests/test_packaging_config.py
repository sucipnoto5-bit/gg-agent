"""打包配置静态回归（issue #91）：externalBin/workflow 不许被改回去。

只读文件断言，不跑 PyInstaller/Tauri——真打包在 release workflow
的 Windows runner 上验，真机冷启动归 #40。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_tauri_bundles_sidecar_external_bin() -> None:
    conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["bundle"]["externalBin"] == ["binaries/gg-agent-sidecar"]
    assert set(conf["bundle"]["targets"]) == {"msi", "nsis"}


def test_shell_looks_for_bundled_sidecar_before_python() -> None:
    main_rs = (ROOT / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    assert "bundled_sidecar" in main_rs
    # 优先级：env 覆盖 > 同目录 externalBin > PATH python
    assert main_rs.index("GG_AGENT_SIDECAR_EXE") < main_rs.index("bundled_sidecar()")
    assert main_rs.index("bundled_sidecar()") < main_rs.index('"-m", "gg_agent.server"')


def test_release_workflow_builds_installer_with_sidecar() -> None:
    wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "windows-latest" in wf
    assert "scripts/build_sidecar.py" in wf
    assert "npm run build" in wf
    assert "tauri build" in wf and "msi,nsis" in wf
    assert "upload-artifact" in wf


def test_ci_builds_frontend() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "frontend:" in ci
    assert "npm ci" in ci and "npm run build" in ci and "npm test" in ci


def test_sidecar_bundles_py7zr_and_binaries_by_default() -> None:
    # 零外置依赖（Sato 2026-12-30 拍板）：py7zr 与 7z.exe/7z.dll/UnRAR.exe
    # 默认随包，--without-py7zr 只是调试退出阀。
    script = (ROOT / "scripts" / "build_sidecar.py").read_text(encoding="utf-8")
    assert "--collect-all" in script and "py7zr" in script
    assert "--without-py7zr" in script
    assert "--add-binary" in script
    for name in ("7z.exe", "7z.dll", "UnRAR.exe"):
        assert name in script
    # vendored 二进制本体在仓库里（构建不依赖构建机装没装 7-Zip）
    for name in ("7z.exe", "7z.dll", "UnRAR.exe"):
        assert (ROOT / "assets" / "bin" / name).is_file(), name
    # 许可证随仓库（LGPL / unRAR 许可合规）
    assert (ROOT / "assets" / "bin" / "README.md").is_file()
    assert (ROOT / "docs" / "licenses" / "7-zip.txt").is_file()
    assert (ROOT / "docs" / "licenses" / "unrar.txt").is_file()


def test_bundled_binaries_match_sha256_manifest() -> None:
    """随包二进制与 SHA256SUMS.txt 逐个对账，被换过字节的文件进不了 CI。

    跨平台真算哈希（二进制是提交进仓库的，哪个 runner 上都能验）。
    """
    import hashlib

    bin_dir = ROOT / "assets" / "bin"
    manifest = bin_dir / "SHA256SUMS.txt"
    assert manifest.is_file(), "随包二进制必须有 SHA256 清单"
    covered: set[str] = set()
    for raw in manifest.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        expected, name = line.split(None, 1) if " " in line else (line, "")
        assert len(expected) == 64 and name, f"格式不对：{raw!r}"
        src = bin_dir / name
        assert src.is_file(), name
        assert hashlib.sha256(src.read_bytes()).hexdigest() == expected.lower(), name
        covered.add(name)
    assert {"7z.exe", "7z.dll", "UnRAR.exe"} <= covered


def test_build_sidecar_verifies_manifest_and_ships_licenses() -> None:
    """出包前核对哈希清单；许可证原文随包分发（LGPL/unRAR 许可要求）。"""
    script = (ROOT / "scripts" / "build_sidecar.py").read_text(encoding="utf-8")
    # 清单核对先于 PyInstaller 调用
    assert script.index("verify_bin_manifest()") < script.index("subprocess.run(cmd")
    assert "SHA256SUMS.txt" in script
    # 许可证进侧车（_internal/docs/licenses），不再只留在仓库
    assert "docs/licenses" in script
    # README 口径：UnRAR 只读，修复能力归完整版 rar（不随包）
    readme = (ROOT / "assets" / "bin" / "README.md").read_text(encoding="utf-8")
    assert "只读" in readme
    assert "解包与恢复记录修复" not in readme
