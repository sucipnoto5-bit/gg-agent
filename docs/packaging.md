# 打包与发版流水线（issue #91）

## 选型

Python 侧车用 **PyInstaller `--onefile`** 冻成单文件可执行程序，
经 Tauri **`bundle.externalBin`** 随 MSI/NSIS 安装到主程序同目录。
壳（`src-tauri/src/main.rs`）找侧车的优先级：

1. `GG_AGENT_SIDECAR_EXE` 环境变量（调试/真机覆盖）；
2. 主程序同目录 `gg-agent-sidecar[.exe]`（安装包形态，干净机器无
   Python 也能冷启动）；
3. PATH 里的 Python 跑 `-m gg_agent.server`（仓库开发形态）。

没选 resources 塞源码+解释器：体积大、路径脆、杀软误报面更大。
onefile 冷启动要解包到临时目录（百毫秒级），换单文件与简单安装
结构；真机若冷启动不可接受，再评估 onedir+resources。

## py7zr

默认**不进包**：约 13MB 原生代码，进不进安装包等 owner 拍板
（见 `pyproject.toml` 的 `7z` 可选组）。构建脚本默认
`--exclude-module py7zr`，避免构建机装了就被顺手冻进去、产物
口径漂移；拍板要进时 `build_sidecar.py --with-py7zr` 或手动触发
release workflow 时勾 `with_py7zr`，代码侧装了才启用，不用改代码。

## 本地打侧车

```bash
uv run --with pyinstaller python scripts/build_sidecar.py
# 产物：src-tauri/binaries/gg-agent-sidecar-<target-triple>[.exe]
```

产物目录已 gitignore，release workflow 现打，不入库。

## Release workflow

`.github/workflows/release.yml`：打 `v*` tag 或手动触发时，在
Windows runner 上依次冻侧车、冒烟启动侧车产物（查端口行）、
`npm ci && npm run build` 构建前端、Tauri 打 MSI/NSIS，
安装包上传为 artifact `gg-agent-windows-installer`。
不自动建 GitHub Release、不打 tag——发不发版仍是 owner 的决定，
artifact 先供真机验收（#40 阻塞项 1：干净 Windows 冷启动）。

CI（`.github/workflows/ci.yml`）另加 frontend job：
typecheck、lint、vitest、build，ubuntu runner。

## 未验边界

- Windows 安装包真机冷启动、杀软/UAC、MSI/NSIS 安装卸载残留：
  等 Genna 真机（#40）。
- macOS/Linux 打包目标未开（#55），externalBin 命名已按 triple
  通用，补 target 时 workflow 加矩阵即可。
