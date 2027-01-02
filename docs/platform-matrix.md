# 平台矩阵与验证状态

GG-Agent 是 Windows + Linux 全平台应用，不是 Windows 优先、Linux 凑合。这份文档记录每块能力在哪个平台真验过，没验的明说没验。

## 平台策略（Sato 2026-12-23 定）

- **主修 Windows**：游戏大多在 PC 与安卓两大平台，本应用面向 PC 游戏玩家，Windows 可用是底线与主线。
- **Linux 支持即可**：同形态第二平台，保持现有验证水平，不追加投入。
- **安卓**：后续提上日程（游戏多为安卓移植/同源），当前不做。
- **macOS 仅辅助测试**：不支持 exe 启动与 Windows 专属链路（转区/注册表/DPAPI），不作发版目标。
- 发版与验收顺序：Windows 真机验收（#40）→ Linux CI 保持绿 → 其他平台不阻塞 v0.1.0。

## 验证状态（2026-12-22 晚，基线 main 61b6df8）

| 能力 | Linux | Windows |
|---|---|---|
| 解压 7z/加密/文件名加密/分卷/改后缀 | ✅ 官方 7-Zip 26.06 真包 | ⚠ CI runner 有 7z 时自动跑，真机未验 |
| RAR5/加密/文件名加密 | ✅ 官方 RAR 7.30 造包、UnRAR 7.30 解 | ⚠ 待真机（CI 无 unrar 会 skip） |
| zip AES/ZipCrypto/CP932、tar.gz/xz | ✅ 真包 | ✅ 合成与标准库路径在 CI |
| 路径穿越/symlink/zip bomb/损坏包 | ✅ | ✅ CI（symlink 建不了时 skip） |
| 图种/自解压/ISO/NSIS/裸 .001/老式 RAR 分卷 | ✅ 真包加官方样例（7z.sfx、NSIS 3.11、Inno 6.0.5/6.7.0），见 archive-formats.md | ⚠ CI 有 7z 时跑测试，真机未验 |
| py7zr 进程内解 7z（密码不上命令行） | ✅ 官方 7-Zip 真包，含 BCJ2 降级 | ⚠ 外部 7z 已改走 stdin（Windows 7z.exe 25.01 待真机复核）；要不要进安装包未定 |
| Inno/BIN-CUE/MDF/xp3 | ⚠ 只识别加人话降级，评估见 archive-formats.md | ⚠ 同左 |
| 安全护栏/隔离区/回滚 | ✅ | ⚠ 盘类型 GetDriveTypeW 待真机 |
| 凭证存储 | ⚠ Secret Service 接口已写，假 secret-tool 验协议，真钥匙串待桌面真机 | ⚠ DPAPI 代码已写，待真机 |
| 下载续传/哈希/监控目录 | ✅ 本地 HTTP 真下载 | ✅ 同代码 CI |
| pan-engine | ⚠ 只 mock 协议，真账号待 Sato 扫码 | ⚠ 同左 |
| MCP/编排/确认门 | ✅ 真子进程端到端 | ✅ CI |
| GUI Tauri | ⚠ 开发模式（浏览器 + 侧车）真跑通过；Tauri 壳未做 Linux 构建验证 | ⚠ macOS arm64 调试包跑通（2026-12-21）；Windows 真机窗口启动待 #40；页面已接真实 API（#66/#80） |
| 打包 | ⚠ 见 D10 试打包 | ❌ MSI/杀毒待真机 |

## 平台决策

- 凭证：Windows 用 DPAPI，Linux 用 Secret Service（secret-tool，数据库只存引用 id）。两边都没钥匙串时拒绝保存，绝不明文，也不自研加密。
- 软删除：两平台都走自建隔离区，行为一致；Windows 回收站因超配额和网络盘会真删，不作默认。
- 外部工具：7-Zip 和 unrar 两平台都有官方版，代码按 7z/7zz/7z.exe、unrar/UnRAR.exe 查找，子进程一律关 stdin、UTF-8 解码、C.UTF-8 locale。
- 路径：统一 pathlib，游戏名和下载文件名都做穿越清洗；Windows 长路径规范化在 D10 四区制里，真机验证前不宣称支持。
- CI：现在只有 windows-latest。建议 owner 把 lint-test 改成 windows+ubuntu 矩阵，并在两边装 7-Zip/unrar，真实工具测试才会真跑而不是 skip。agent 按规范不改 workflows，这条请 owner 操作。
