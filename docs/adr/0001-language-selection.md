# 语言选型决策：Python 主体 + Rust 热点 + Tauri GUI

> 状态：待用户确认
> 决策日期：2026-12-20

## 候选方案对比

| 方案 | 优势 | 劣势 | 适合度 |
|---|---|---|---|
| **纯 Python** | 生态最全（本项目全部脚本资产是Python）；开发最快；Ollama/Playwright/py7zr 原生支持 | GUI 弱（PyQt 体积大/观感差）；打包体积大（PyInstaller ~80MB）；性能瓶颈处无解 | ★★★☆ |
| **纯 Rust** | 性能极致；单二进制分发；Tauri 原生 | 开发慢（本项目迭代速度要求高）；Ollama/Playwright 等生态需 FFI 桥接；密码字典/魔数库等" glue 代码"写起来啰嗦 | ★★☆ |
| **Python + Rust 混合（推荐）** | 各取所长：Python 做编排/适配/原型，Rust 做性能热点 | 构建链复杂（PyO3/maturin）；团队需两种语言能力 | ★★★★★ |
| **Go 单语言** | 单二进制；并发好；ziplark 先例 | galgame 工具链生态薄弱（无 Ollama SDK/Playwright 替代品）；GUI 更弱 | ★★☆ |

## 推荐：Python 主体 + Rust 热点 + Tauri GUI

### 分层架构

```
┌─────────────────────────────────────────────┐
│  GUI 层：Tauri 2 (Rust shell + Web 前端)     │  ← 用户交互
│  前端：React + TypeScript + Tailwind         │
├─────────────────────────────────────────────┤
│  Agent 编排层：Python                        │  ← 任务规划/路线决策/用户确认
│  （Claude Code 风格 Agent loop + MCP server） │
├─────────────────────────────────────────────┤
│  模块适配层：Python                         │  ← M1~M5 各模块的适配器
│  （网盘driver/解压调度/翻译后端/存档解析）    │
├─────────────────────────────────────────────┤
│  性能热点：Rust (PyO3 扩展模块)             │  ← 仅在 profiling 证明需要时引入
│  （候选：大文件哈希/魔数扫描/批量LZ4解压）    │
└─────────────────────────────────────────────┘
```

### 为什么不全 Rust

1. **迭代速度**：galgame 工具需要快速适配新游戏/新网盘/新格式，Python 的胶水代码效率不可替代
2. **生态绑定**：Ollama 官方 SDK 是 Python/JS；Playwright 最强是 Python；本项目全部脚本资产（IL2CPP写回/lz4hc重压缩）是 Python——**重写为 Rust 等于丢弃已验证资产**
3. **Agent 生态**：MCP server 的参考实现（ATT/renpy-translator/Lingo-Translate）全是 Python/TS，Python 做 MCP server 最顺
4. **性能真实需求低**：瓶颈在外部进程（aria2下载/7-Zip解压/Ollama推理/游戏运行），不在 Python 自身代码

### 为什么不全 Python

1. **GUI 观感**：PyQt/PySide 体积大（~150MB）、打包麻烦、观感差；Tauri 2 前端用 Web 技术，体积小（~10MB）、观感好、跨平台
2. **未来热点**：如果后续遇到性能瓶颈（如批量处理 10GB 文本的哈希/解压），Rust 扩展模块按热点逐个引入，不预先过度设计

### Rust 引入时机（不预先写）

| 候选热点 | 触发条件 | Rust 方案 |
|---|---|---|
| 大文件 SHA256 校验 | 单次校验 >500ms | `ring` / `sha2` crate |
| 魔数扫描（全盘格式识别） | 扫描 >10万文件 | `memmap2` + 字节匹配 |
| 批量 LZ4 解压/压缩 | 单 bundle >1GB 且 Python lz4 模块慢 | `lz4_flex` crate（纯 Rust，无 C 依赖） |
| 并发网盘请求调度 | >10 网盘同时操作 | `tokio` + `reqwest` |

**原则**：先用 Python 标准库/第三方库跑通，profiling 证明是瓶颈再换 Rust。绝不预先优化。

### Tauri 2 集成方式

```
GG-Agent/
├── src-tauri/          # Rust shell（Tauri 主体，薄）
│   ├── src/main.rs     # Tauri 启动 + 侧车进程管理
│   └── tauri.conf.json
├── src/               # Python 后端（Agent编排+模块适配）
│   ├── agent/         # Agent loop + MCP server
│   ├── m1~m5/         # 五模块
│   └── core/          # 安全护栏/日志/加密/SQLite
├── frontend/          # Web UI（React+TS+Tailwind）
│   └── src/
└── pyproject.toml     # Python 依赖（uv 管理）
```

**侧车模式（IPC 选型已定：本地 HTTP，ADR-0002）**：Tauri shell 启动时 spawn Python 后端进程
（`gg-agent serve`，本地 HTTP 服务，绑定 127.0.0.1 随机端口），前后端通过 HTTP/WebSocket 通信。
选 HTTP 而非 Tauri invoke 的理由：①MCP server 与 HTTP 同构（stdio→HTTP 桥接零成本）；
②Python 后端脱离 Tauri 独立可测（curl 直接打）；③浏览器调试友好；④invoke 通道留给
壳自身能力（窗口/托盘/打包），业务通道全走 HTTP，职责清晰。
Python 后端独立可测试（不依赖 Tauri），CLI 模式也能跑（`gg-agent` 命令；入口在 `gg_agent/__init__.py:main`，后续按需拆分 `cli`/`server` 子模块）。

### 打包与分发

| 组件 | 打包方式 | 体积预估 |
|---|---|---|
| Tauri shell | `tauri build` → MSI/MSIX | ~8MB |
| Web 前端 | Tauri 内置（编译进 shell） | 含上 |
| Python 后端 | PyInstaller --onedir 或 uv 虚拟环境 + 启动脚本 | ~60MB（含依赖） |
| 外部工具 | 首次运行引导下载（7-Zip/aria2/Ollama）或内置便携版 | 按需 |
| **总计** | | **~70MB**（不含外部工具） |

对比纯 Electron 方案（~150MB）和纯 PyQt（~120MB），Tauri+Python 侧车体积最优。

## 待确认项

1. **Tauri 2 vs Electron**：倾向 Tauri（体积小/内存低/Rust shell 为未来热点留路），但 Electron 生态更成熟、团队可能更熟 JS——你定
2. **Python 包管理**：uv（推荐，快）vs poetry vs pip——倾向 uv
3. **MCP server 是否 MVP 就要**：倾向 MVP 就带（这是 Agent 层的核心价值，且参考实现多）
4. **前端框架**：React+TS（推荐，生态大）vs Vue（你之前项目用过 Vue？按你习惯）