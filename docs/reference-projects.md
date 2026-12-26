# 开源参考项目清单（抄而不是从零写）

> 调研日期：2026-12-20
> 原则：每个模块找成熟开源项目作为底座，GG-Agent 只做编排+适配+UI，不重复造轮子。

## M1 资源库 + 下载

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [aria2](https://github.com/aria2/aria2) | 直链下载引擎 | GPLv2 | 外部进程调用，多协议/断点续传/多线程 |
| [Playwright](https://github.com/microsoft/playwright-python) | 网盘浏览器自动化 | Apache-2.0 | Python库，扫码登录+转存操作 |
| [youtube-dl/yt-dlp](https://github.com/yt-dlp/yt-dlp) | 参考：通用下载器架构 | Unlicense | 架构参考（提取器+下载器+后处理三段式） |
| [LCTA](https://github.com/HZBHZB1234/LCTA-Limbus-company-transfer-auto) | 参考：汉化包下载+安装流程 | MIT | 抄其"多平台汉化包一键下载与安装"设计 |

**GG-Agent 自研部分**：资源库 SQLite schema + 网盘适配器（每网盘一个 driver）+ 链接健康检测。

## M2 解压 + 密码库

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [7-Zip](https://github.com/mcmilk/7-Zip-zstd) | 主力解压内核 | LGPL | 外部进程调用（7z.exe），支持 7z/zip/rar(读)/tar/gzip/bzip2/xz/zstd |
| [unRAR](https://www.rarlab.com/rar_add.htm) | RAR 解压（只读，无写支持） | UnRAR license（禁止用源码重建 RAR 压缩算法） | rarfile 库的推荐后端，完整 RAR3/RAR5 解压 |
| [py7zr](https://github.com/miurahr/py7zr) | Python 7z 库级访问 | LGPL-2.1 | 不依赖外部进程的 7z 读写（备选后端） |
| [rarfile](https://github.com/markokr/rarfile) | Python RAR 解析 | ISC | 纯 Python 解析 RAR 头部+调用外部 unrar/7zip 解压 |
| [ziplark](https://github.com/zhitongblog/ziplark) | 参考：Rust 解压引擎+CLI+MCP | MIT | **重点参考**：RAR 分卷/加密/SFX 处理、魔数检测、MCP server 设计 |
| [rarchive](https://github.com/gelenmedya/rarchive) | 参考：纯 Rust RAR/ZIP/7z 读取 | MIT（13 star、0.1 版，未经社区验证） | 参考其"不依赖 UnRAR 的纯 Rust RAR5 读取"思路 |
| [hashicorp/go-extract](https://github.com/hashicorp/go-extract) | 参考：安全解压库 | MPL-2.0 | 参考其防路径穿越/资源耗尽/symlink 攻击的安全设计 |
| [GARbro](https://github.com/morkt/GARbro) | 游戏封包解包（xp3/arc等） | MIT | 外部进程调用，KiriKiri .xp3 等游戏格式解包 |
| [KrkrExtract](https://github.com/xmoezzz/KrkrExtract) | KiriKiri xp3 专用解包 | 无许可证，仓库已归档（2022-01） | 只看思路，不抄代码、不随包分发 |

**GG-Agent 自研部分**：魔数识别（不信任后缀）+ 嵌套解压编排 + 密码库匹配 + 编码转码（CP932）。

### 解压内核兼容性方案（回应"7-Zip不兼容所有格式"）

**多级后端策略**（按格式自动选后端）：

```
格式检测（魔数）
  ├── zip/7z/tar/gzip/bz2/xz/zstd → 7-Zip（7z.exe）
  ├── RAR3/RAR5（含加密/分卷/SFX）  → unrar（完整支持）或 7-Zip（只读）
  ├── 游戏封包（xp3/arc/cab/pak…）  → GARbro / KrkrExtract / 专用工具
  ├── 改后缀伪装                    → 魔数检测后按真实格式走上述分支
  └── 未知格式                      → file/inspect 工具识别 → 报告用户
```

关键：不指望单一工具通吃。GG-Agent 的解压模块是**调度器**，按魔数+格式选后端，每个后端独立可替换。

## M3 AI 翻译

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [LunaTranslator](https://github.com/HIllya51/LunaTranslator) | **实时翻译主力**（HOOK模式） | GPLv3 | 集成其 HOOK 引擎，适配 200+ 视觉小说引擎 |
| [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator) | **Unity 游戏翻译** | MIT | BepInEx 插件，Unity Mono/IL2CPP/CoreCLR 全支持 |
| [BepInEx](https://github.com/BepInEx/BepInEx) | Unity mod 加载器 | LGPL-2.1（随包分发需附许可证与源码获取方式） | XUnity 的依赖，自动安装 BepInEx+XUnity |
| [GoBlingChair](https://github.com/duangduangbor/GoBlingChair) | **离线完整翻译+写回** | MIT | 参考其 Unity 解包→翻译→回填→重打包全流程 |
| [ATT](https://github.com/yexi-by/att) | **翻译流水线 IR+SQLite** | AGPL-3.0 | 参考其 Scope→Group→Unit IR、6表 SQLite、术语挖掘设计 |
| [GameStringer](https://github.com/rouges78/GameStringer) | 参考：全自动翻译管线 | Source-Available | 参考其"引擎检测→提取→翻译→质检→写回"管线设计 |
| [GameLingo](https://github.com/kunal-gswm/GameLingo) | 参考：本地翻译+安全写回 | MIT（1 star，未验证） | 参考其 Argos Translate 离线 NMT + SHA256 校验回滚 |
| [Ollama](https://github.com/ollama/ollama) | 本地 LLM 推理引擎 | MIT | 翻译后端（qwen2.5/hunyuan-mt 等模型） |
| [UnityPy](https://github.com/AssetRipper/UnityPy) | Unity 资源包解析与写回 | MIT | 可选依赖 `unity`：读写 Unity Localization 字符串表（StringTable） |
| [MisakaTranslator](https://github.com/hanmin0822/MisakaTranslator) | 参考：Hook+OCR 双模式 | GPL-3.0（2025-02 后未更新） | 参考其 OCR 兜底方案 |

**GG-Agent 自研部分**：Agent 路线决策器（引擎检测→选 A/B/C 路线）+ 翻译审校 UI + 质量排序。

### 路线 C（实时翻译）关键发现

LunaTranslator 的 HOOK 引擎集（enginecollection32.cpp）覆盖 **200+ 引擎**：
KiriKiri / Unity / RenPy / Wolf RPG / RPG Maker / ONScripter / SIGLUS /
Nitroplus / TypeMoon / 大量冷门 galgame 引擎……

**结论**：路线 C 不需要自研 HOOK，直接集成 LunaTranslator 的 HOOK 内核。
GG-Agent 做的是：自动检测游戏引擎 → 自动配置 LunaTranslator → 自动选择翻译后端。

## M4 数据修改

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [Cheat Engine](https://github.com/cheat-engine/cheat-engine) | 内存扫描/修改 | 无 LICENSE 文件（保留所有权利） | 只参考 table 格式与思路，不抄代码 |
| [ArtMoney](https://www.artmoney.ru/) | 参考：简化内存修改 | 闭源免费 | 参考其 UI 设计（扫描→锁定→修改） |
| [RPG Maker Save Editor 系](https://github.com/search?q=rpg+maker+save+editor) | RPG Maker 存档编辑 | 各 | 参考 .rpgsave/RPG00.scn 等格式解析 |
| RPG Maker 存档编辑器（待选型） | RPG Maker MV/MZ 存档 | 待核实 | 原链接查无此仓已删除；选型时落到具体仓库再核许可证（见 issue #1） |

**GG-Agent 自研部分**：.es3 等小众存档解析 + 安全护栏四步（备份→写入→校验→回滚）+ Agent 提议-用户确认流程。

## M5 游戏库 + 清理

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [send2trash](https://github.com/arsenetar/send2trash) | Python 回收站 API | BSD-3-Clause | 软删除标准实现（跨平台） |
| [dupeGuru](https://github.com/arsenetar/dupeguru) | 参考：重复文件检测 | GPL-3.0 | 参考其去重算法（游戏多版本清理） |
| [WinDirStat](https://windirstat.net/) | 参考：磁盘占用分析 | GPL-2.0 | 参考其目录树可视化+占用热力图 |

**GG-Agent 自研部分**：四区目录管理 + 游戏库索引 + 广告垃圾文件识别 + 卸载确认流程。

## Agent 编排层参考

| 项目 | 用途 | 许可证 | 复用方式 |
|---|---|---|---|
| [ATT](https://github.com/yexi-by/att) | Agent+CLI 协作汉化 | AGPL-3.0 | **重点参考**：其 skills/translate-with-att/SKILL.md 设计（Agent 主导侦察→规则→审校→验收） |
| [renpy-translator](https://github.com/yschdxm/renpy-translator) | MCP 接入+项目管理 | MIT | 参考其 MCP server 设计（AI Agent 直接操作翻译项目） |
| [Lingo-Translate](https://github.com/ProjectErotic/Lingo-Translate) | MCP server+Go CLI | MIT（1 star，未验证） | 参考其 `lingo mcp` 设计（stdio MCP，Agent 检查/提取/翻译） |

**结论**：GG-Agent 的 Agent 层应采用 **MCP server 模式**——暴露标准 MCP 接口，
让 Claude Code / Cursor / 任何 AI Agent 都能直接操作 GG-Agent 的全部能力。
这与 ATT/renpy-translator/Lingo-Translate 的设计趋势一致。

## 新底座建议（issue #1 Muse 调研补充，未实测项排入周1 spike）

| 项目/服务 | 用途 | 许可证 | 成熟度 | 核实日期 | 复用方式 |
|---|---|---|---|---|---|
| [VNDB Kana API](https://vndb.org/d12#) | 游戏元数据主源（免认证，限流200/5min，批量排队缓存） | 开放API | 成熟（VNDB 运营十余年） | 2026-12-20 | 自写薄客户端（第三方 Python 客户端均停更） |
| [Bangumi API](https://bgm.tv/dev/api) | 补中文名（搜索默认排除 NSFW） | 开放API | 成熟 | 2026-12-20 | 自写薄客户端，主源放 VNDB |
| [OpenList](https://github.com/OpenListTeam/OpenList) | 网盘聚合（用户自装实例，GG-Agent 只连 127.0.0.1 不碰凭证） | AGPL-3.0 | 活跃 | 2026-12-20 | **不打包**（AGPL）；长期优于自写五个 driver |
| [pan-engine](https://github.com/MoyerZhang-Claude/link-downloader)（link-downloader 的 `pan/`） | **M1 网盘下载主引擎**（issue #3/ADR-0003）：Go 独立后台进程，stdin/stdout JSON 协议（protocol.json 52 方法+事件流）；Provider 百度/夸克/123/Mega/PikPak/直链/Telegram/磁力；扫码登录+DPAPI+验证码挂起+多连接续传 | GPL-3.0 | 活跃（1832 star，2026-10 建仓，迭代快但单人维护+AI生成） | 2026-12-20 | **外部进程 JSON 协议调用**（不链接不打包，用户自装或引导下载+附许可证说明）；**锁版本**+适配层隔离协议变化；spike-5 实测（凭证不出本机+日志脱敏审计）；详见 ADR-0003 |
| [Translumo](https://github.com/robinied/Translumo) | 路线C 的 OCR 兜底成品 | Apache-2.0 | 中（免费接口稳定性待实测 spike-2） | 2026-12-20 | 外部进程调用 |
| [MORT](https://github.com/morkt/MORT) | hook 显示端（文本提取渲染） | MIT | 成熟（GARbro 同作者） | 2026-12-20 | 外部进程/库级 |
| [filetype.py](https://github.com/h2non/filetype.py) / [puremagic](https://github.com-b-w/puremagic) | 魔数表打底（解压格式识别） | MIT | 成熟 | 2026-12-20 | 库级依赖，自研仅编码判定+调度 |
| PotatoVN / Vnite / LE转区 | 竞品设计参考（压缩包自动入库/可配置扫描器/启动器刚需） | 各异 | — | 2026-12-20 | **只抄设计不拿代码**；MVP 至少留"启动前置命令"字段 |

## 成熟度分层说明（issue #1：0-36 star 新项目不与成熟底座混排）

| 层级 | 标准 | 本项目涉及 |
|---|---|---|
| **成熟底座** | >1000 star 或运营 5 年+，社区活跃 | 7-Zip、aria2、LunaTranslator（14.7k）、XUnity、Ollama、VNDB、Bangumi、GARbro（1.5k）、send2trash |
| **活跃项目** | 100-1000 star，近一年有更新 | rarfile、py7zr、Playwright、ATT（62 star 但设计参考价值高）、MORT |
| **参考级** | <100 star 或停更，只抄设计/思路不依赖 | GoBlingChair（0）、ziplark（30）、rarchive（13）、GameLingo（1）、KrkrExtract（已归档）、Misaka（停更）、Cheat Engine（无 LICENSE 只参考格式） |

规则：参考级项目**不进运行时依赖**，只出现在设计文档；升级为活跃级需重新核实许可证与 star。
许可证列**不许留空**（无 LICENSE 的显式标"无 LICENSE（保留所有权利）→ 只参考不抄代码"）。

## 许可证合规提醒

| 许可证 | 影响 | 涉及项目 |
|---|---|---|
| **AGPL-3.0** | 如果 GG-Agent 链接其代码并分发，GG-Agent 必须开源 | ATT（只参考设计）、OpenList（只连不打包） |
| **GPLv2/v3** | 外部进程调用不受传染（aria2/7-Zip/LunaTranslator 作为独立进程） | aria2, 7-Zip, LunaTranslator, dupeGuru, Misaka |
| **LGPL-2.1** | 动态链接可用；随包分发需附许可证与源码获取方式 | BepInEx, py7zr |
| **MIT/Apache/BSD** | 可自由链接/修改/闭源分发 | XUnity, GoBlingChair, send2trash（BSD-3）, Playwright, filetype.py, MORT, Translumo |
| **UnRAR license** | RAR 解压可用（只读），不可用于实现 RAR 压缩算法 | unrar |
| **MPL-2.0** | 文件级 copyleft，链接安全 | hashicorp/go-extract（只参考设计） |
| **Source-Available** | 可查看/修改，商用需授权 | GameStringer |
| **无 LICENSE** | 保留所有权利，只参考格式/思路，不抄代码 | Cheat Engine, KrkrExtract |

**策略**（ADR-0002 决策二已定死 LunaTranslator 形态，矛盾消除）：
- GG-Agent 主体 **MIT**（LICENSE 文件已补，与 pyproject 一致）。
- GPL/LGPL/AGPL 组件一律**外部进程调用或只连本地实例**（不链接、不注入 DLL）：
  LunaTranslator 定为外部进程+配置文件驱动（ADR-0002），不注入 GPL DLL 进游戏进程。
- 随包分发的第三方二进制（7-Zip/aria2 等）各自遵循上游许可证，分发时附许可证文本与获取途径。
- 参考级项目不进运行时依赖，只出现在设计文档。