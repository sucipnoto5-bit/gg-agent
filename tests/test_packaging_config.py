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


def test_sidecar_build_excludes_py7zr_by_default() -> None:
    script = (ROOT / "scripts" / "build_sidecar.py").read_text(encoding="utf-8")
    assert "--exclude-module" in script and "py7zr" in script
    assert "--with-py7zr" in script
