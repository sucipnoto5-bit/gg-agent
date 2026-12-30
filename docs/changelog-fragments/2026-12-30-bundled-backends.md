## 解压后端随包内置（零外置依赖，Sato 2026-12-30 拍板）

- `discover_exe` 改为**随包目录最优先**：frozen 态查侧车同目录 / `_internal` /
  `sys._MEIPASS`（onefile），开发态查仓库 `assets/bin/`，之后才退 PATH 与
  系统安装目录。7z 与 unrar 共用该入口，一处改两家生效。
- `7z.exe`（25.01）+ `7z.dll` + `UnRAR.exe` vendored 进 `assets/bin/`，
  经 PyInstaller `--add-binary` 随包分发——系统装没装 7-Zip/WinRAR 都不影响。
- py7zr 默认进包（`--collect-all py7zr`），`build_sidecar.py` 的
  `--with-py7zr` 反转为 `--without-py7zr`（仅调试退出阀）；release.yml
  的 `uv sync --extra 7z` 变为无条件。
- 许可证合规：未修改二进制原样分发，7-Zip LGPL-2.1 与 unRAR 许可原文
  落 `docs/licenses/`，来源与版本登记在 `assets/bin/README.md`。
- 验证：干净 PATH + 伪造 ProgramFiles 环境下，BCJ2 包经随包副本
  解压成功（task done、产物核对）；全量门禁 ruff+pytest 通过。
