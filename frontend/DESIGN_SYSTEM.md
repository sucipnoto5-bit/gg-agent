# GGA 设计系统

GG-Agent（GGA）是本地优先的 GalGame 工作台。Agent 负责接收目标、展示计划和跟进结果，游戏库负责浏览收藏和单款游戏的操作。手动工具保留，用户不必为了完成一次入库逐页填写相同的信息。M4 数据修改尚未接入，不显示可执行的修改控件。

## 舞台与导航

桌面壳以 1100 × 720 为基线。66px 顶栏放品牌、工作区名、全局搜索与指令、添加、隐私和任务。侧栏默认依次排列 Agent、游戏库、获取游戏、解压、翻译工坊、存档、存储与清理、设置。Agent 页面可以独立开窗，游戏库保留海报和列表视图，搜索、添加、任务和详情按需展开。

| 视口宽度 | 舞台布局 |
| --- | --- |
| ≥ 1040px | 侧栏（图标 + 文字）+ 主舞台。 |
| 760–1039px | 侧栏缩为 62px 图标轨道，文字改用 aria-label；工作区名隐藏。 |
| < 760px | 侧栏改为 62px 底部导航，顶栏 56px，底部状态栏隐藏；舞台单列，抽屉全屏。 |
| < 460px | 搜索框只留图标。最小视口 360px，不产生页面横向滚动。 |

窗口高度不足 600px，或开启「紧凑侧栏」时，导航项只留图标。断点定义在 `src/shell/shell.css`。

## 信息架构与接口边界

首次启动默认打开 Agent，已有启动页偏好不变。设置里可以调整侧栏顺序、隐藏次要页面、恢复默认布局。Agent、游戏库、设置和当前启动页不能隐藏。隐藏不代表关闭功能，仍可通过 Ctrl/Cmd+K 进入。

| 工作区 | 可接入的真实操作（客户端方法） | 仅作设计预留，不能生成成功态 |
| --- | --- | --- |
| M5 游戏库 | `games` 按名称列出已登记游戏，`scan` 扫描工作区，`deploy` 部署并登记，`gameMeta` 取封面与资料，`updateGameMeta` 只 PATCH 改动字段，`storage` 含隔离区，`junk` 只列候选，`prelaunch` 只读体检，`launchPlan`/`launch` 一键启动（先拼计划核对降级链再执行，失败逐环说人话），`launchProfileGet`/`launchProfileSave` 每游戏启动记忆，`launchFeedback` 回报结果换分类建议，`vndbMatch` 按标题查 VNDB 条目与发行版（五态各自说明下一步，多候选不自动绑定），`patchCheck` 补丁类型/发行版标注与本体兼容检查（未知不冒充人工），`quarantine*` 浏览隔离区并按「计划 → 确认 → 执行」恢复或清理过期项，`workspaces`/`openWorkspace` 切换已有工作区目录 | 手选封面、最近游玩、游玩时长、打开目录、人工绑定 VNDB 条目 |
| M1 获取游戏 | `detect` 识别分享，`download` 提交，`downloads` 查询记录；直链可报告进度，网盘 `submitted` 只表示已提交；`openlistList`/`openlistDownload` 经 OpenList 中转浏览网盘目录并下载（面包屑导航，未配置诚实说明） | 任意系统目录导入、暂停、重新排队和完整网盘进度 |
| M2 解压 | `files` 选择工作区文件，`extractPlan` 预检，`extractJob` 解压或解压后部署，`repairVolumes` 按确认过的清单修分卷名，`verifyVolumes` 提交逐卷哈希只读校验任务并显示报告；`jobs`/`cancelJob`/`retryJob` 查看持久化任务历史并取消或重试；密码库操作取决于系统凭证后端 | 任意文件拖入工作区、逐个密码匹配进度 |
| M3 翻译工坊 | `parseShare` 解析现成汉化文案，`engine` 检测引擎并预览实时翻译配置，`lunaWsStatus`/`lunaWsProbe`/`lunaWsStart`/`lunaWsStop` Luna 原文消费端探测与受控启停（HOOK 判定如实显示），`translateInfo`/`translateSave`/`translateTest` 后端配置、key 只写不读、逐个测试，`translateText` 手动翻译带降级链与缓存标记，`clipboardStatus`/`clipboardStart`/`clipboardStop` 剪贴板监听（云后端开启前先确认会把内容发出去） | 在线搜索当前返回 501；完整翻译写回、术语审校未接入；OCR 未实现（界面明说待选型） |
| M4 存档 | `games` 的 `save_path` 仅是识别到的位置；没有路径不等于没有存档 | 存档列表、修改模板、备份、写入、SHA256 校验及失败回滚均无侧车端点 |

**Agent 与后台任务。** Ctrl/Cmd+K 可查找本地游戏、跳转页面或把指令交给 Agent。任务状态在页脚任务中心查看。对话只保留在当前窗口内存，最多 30 轮。Agent 输入框下方显示内核状态：接入 ACP 内核时写「当前连接：内核名（ACP 内核）」，多个可用（codex / claude / gemini / dsh）给下拉切换；未接模型显示「本地指令 · 未接模型」，并在输入区上方逐内核列出安装命令与「装好后点新对话或刷新」的下一步，不编造模型可用。内核的思考过程折叠为「思考过程」，工具调用逐条列名与状态（`mcp__gg-agent__x` 显示为 `gg-agent · x`），末尾给上下文用量；正文、思考、工具调用、用量都从同一路 ACP session/update 事件流累积，SSE 断了用轮询按序号补齐。

**本地入库。** 只从下载区返回的候选匹配文件，同名时请用户选择。先通过 `extractPlan` 检查压缩包，列出来源、解压目录、游戏目录和体积。确认时再次比对文件大小、修改时间和预检摘要，发生变化则停下。`extractJob` 负责后台解压和部署。当前窗口保留对话时，收到带部署路径的完成回执才调用 `prelaunch`，每份回执只自动体检一次。新对话、关闭窗口不会取消已提交的侧车任务，但不能保证后续体检继续运行。分享文案只做识别，主窗口可转交获取页，不自动下载。

**确认与预览。** 清理和卸载使用各自的 `Plan → Confirm → Execute`，确认绑定最后展示的计划。勾选范围改变须重新预览、重新确认，不可沿用旧确认。存档涉及卸载范围时只可返回处理。写入预览依次展示「备份 → 写入 → SHA256 校验 → 失败回滚」，未收到真实结果前不点亮任何完成标志；成功时回滚标为无需执行。凭据只能经本地受保护存储或运行时注入，掩码默认开启，按需短时查看或复制；日志、气泡、截图和事件明细不得原样输出凭据或完整分享文案。`TODO`：无端点能力放独立的强类型预览适配器，显式标注「演示」，生产默认不可操作；不得扩展 `src/types/api.ts` 冒充后端数据。

**外观。** 支持内置二次元氛围图、本地自选壁纸、低饱和流光三种模式；背景浓淡 `--bg-opacity` 直接映射壁纸媒体层不透明度，亮度 `1 - --bg-dim` 由独立 `.wall-dim` scrim 压暗（两者不相乘），模糊半径由 `--bg-blur` 控制（0 模糊不额外外扩裁切）。全窗口只有全局 ambient 一层壁纸，Agent 起始卡与游戏库横幅透出同一壁纸、叠全高文字 scrim，不另画第二份 `var(--art)`（卡片内外位置/亮度一致，视频/动图在卡片内也持续播放）。选中封面后保留其取色，悬停或聚焦另一张只临时改变边缘光晕，离开恢复选中色。封面完整展示，必要时用同图柔焦衬底补齐比例。本地视频/动图背景由全局 ambient 媒体层播放（切页面不卸载、也不被静态 `--art` 海报层或卡片不透明底盖住）；外部壁纸仓库：导入的外部壁纸流式落盘到工作区 `.wallpapers` 并从磁盘按 Range 播放（支持超过 1GB 的大视频，不再受 IndexedDB 容量与 16/32/96MB 小门槛限制）；画廊中外部壁纸带蓝色选中框，只有当前选中外部壁纸时才在下方显示「删除这个壁纸」按钮（从仓库移出并把文件软删除进 `.quarantine`），选中内置壁纸时绝不出现删除按钮；旧 IndexedDB 壁纸首次加载自动迁移到磁盘仓库。「静置赏壁纸」（默认开，可在设置关闭，时长为数字输入框自定义秒数，最小 0.1 秒、范围 0.1–60 秒）：鼠标停在卡片/按钮/导航/滚动条之外的透明留白处不动达设定时长（抗 4px 内鼠标微抖）后，侧栏、顶栏、状态栏、内容与悬浮译文浮层平滑虚化淡出，壁纸同步 blur 归零、浓淡拉满并减轻压暗；鼠标位移 ≥4px、点击、按键、滚轮或窗口失焦立即平滑还原，隐私模式或 local 壁纸未加载完成时不启用。导入时给尺寸建议：横版 1920×1080 或更高（16:9/16:10），动图 ≤1280×720（<32 MB），视频 1920×1080 / 30fps / 10–30 秒循环（<96 MB）。动态背景仅用低频、低对比的 transform/opacity 变化，目标 60fps；不得循环播放吸引注意的动画。隐私模式采用低调伪装（不宣告）：界面保持当前页正常骨架、页面名与毛玻璃质感不变，只关闭壁纸与封面光晕；游戏封面改用中性占位插画与「游戏」字样，任务名/路径/下载目标/历史对话用中性文案或隐藏，全页与左上角均不出现「隐私模式」文字提示；仅由右上角眼睛图标切换（图标恒定 Eye，aria-pressed 表状态），隐私模式下无法辨认对象的操作（取消/重试/删除/确认范围）不给出执行入口。操作确认仍须清楚说明影响范围，无法辨认对象时要求先退出隐私模式再操作。

## 颜色、材质与字体

页面的观感来自封面裁切图、低透明海夜色遮罩、雾面卡片和很克制的边缘高光；封面主色只用于该封面光晕或可换的操作强调色，不能改变正文/状态色，也不能影响可读性。默认 `ocean` 深海夜蓝；`mist` 雾紫炭灰；`light` 与樱粉淡色 `sakura` 为明亮主题。强调色支持 `sky`、`lilac`、`sakura` 三种颜色，避免让强调色 mint 与“完成”绿混淆。大背景图层用 `--bg-dim` 与 `--bg-blur` 独立调暗、柔焦，正文背后用 `--text-backdrop` scrim；玻璃表面只在对比度足够时使用 16–24px blur。无 backdrop-filter 时是高不透明平面，隐私或省电模式去掉背景图片光晕和模糊。面板用细内侧高光描边和柔和双层阴影，避免霓虹描边、刺眼光晕和全屏透明层。

`--font-ui` 先用 Segoe UI Variable / Segoe UI，再回落苹方、微软雅黑和 Noto Sans CJK；`--font-code` 用 Cascadia Mono、系统等宽，中文系统字体回退。按钮、状态和图标旁保留可读文字；任务状态不能只凭颜色、图标或动画传递。空状态给一句当前真实情况和一个可用的下一步；没有封面或壁纸时使用实色底与明确空态，不铺虚构游戏卡片。

### 可读性验收

- 普通文字与真实背景最差状态（背景图打开、两层玻璃叠加）≥ 4.5:1；18px 粗体/24px 正文大字 ≥ 3:1。信息标签、表格值、辅助提示按普通文字标准验收，不能仅因字号缩小就变成低对比灰字。
- 控件轮廓、焦点环与相邻背景 ≥ 3:1；焦点环为至少 2px，并与控件相隔 3px。玻璃内容的对比按实际混合后的色值测，不以面板色单独代替。
- 可交互命中区不小于 36 × 36 CSS px；纯图标要有名称和 tooltip。仅展示装饰的文字叠图加 scrim，不以模糊代替对比。

## 任务状态、控制与反馈

| 展示状态 | 依据 | 图标与文字 |
| --- | --- | --- |
| `idle` | 未开始、排队，或外部引擎仅返回 `submitted` | 时钟 · 排队中 / 已提交，等待文件 |
| `working` | `running`，仅在有真实进度时显示百分比 | 进度环 · 进行中 |
| `needs_you` | 等待用户输入或确认的有效计划，不是后端任务枚举 | 对话框 · 等你处理 |
| `blocked` | `failed`、缺卷、存档阻断或权限错误 | 警示三角 · 暂时无法继续 |
| `done` | `done` 且已取得目标结果，排除仅提交网盘的回执 | 勾选 · 已完成 |

每态始终显示图标和短文字。UI 样式钩子是 `[data-state]`，以 `--state` 取色。错误给出下一步，不只显示代码。

任务中心读取侧车持久化的任务历史（默认最近 100 条，重启后保留，底部显示总条数）。排队或运行中的任务可取消：两次确认，运行中取消要等当前步骤停下，`cancel_requested` 期间显示「正在取消」；已取消归闲置态并标文字。失败或已取消的任务可重试：新建任务并以 `retry_of` 指回原任务，原记录保留；没有重试参数的类型（如分卷校验）不给入口。`password_required` 失败的解压任务可在重试时补密码，密码只进请求体；`interrupted` 的失败说明是本地服务重启打断。隐私模式下看不清是哪个任务，不提供取消与重试入口。顶栏工作区名打开切换面板：只列已有目录、可输入绝对路径，有任务在跑时后端拒绝切换（不打断任务），切换成功后整页重载，其他窗口通过 `workspace` 事件重载。隔离区卡片按侧车条目展示原位置、大小、原因与保留期；恢复走计划→确认→执行，过期清理明确写「真删、不进回收站」，确认后才带 `acknowledge_permanent`。

侧车初次加载可用中性骨架，但只有连接成功才展示由真实 API 返回的值；401、侧车断线和未配置工作区要分开说明，并给重试或输入本地凭据的路径。数据未知显示「未知」，空数组是可确认的空库；请求失败不是空库。M1 明确网盘是否配置；引擎未接入就保留明确说明，不能假造任务。M2 显示读取计划、缺卷、解压目标冲突和安全拦截，密码只短暂在本地表单交给请求，不回显到消息、详情或日志。M3 显示可解析的现成汉化文案路线、资源候选的来源及版本；在线搜索没有资源站源就说未接入。M4 仅以后实现；规划中的预览应使用隔离的强类型，不冒充上线能力。写入操作的前置审批须说明实际影响范围，并在写前备份、SHA256 校验，失败时回滚。

M5 把实际行为称为「隔离区」，不是系统回收站；以「计划 → 明确二次确认 → 执行」解释可复原性，卸载前列出目录、体积及存档，存档仍在删除面内就阻断。清理、卸载成功与否看执行结果；只有成功返回才显示完成，计划生成或提交后台任务都不能显示为已完成。连接恢复与 SSE 断开不能抹掉任务终态或把 `submitted` 的网盘任务说成文件已到。

## 交互与键盘

侧栏、游戏卡、搜索结果、下拉项、审批弹窗和每个按钮都有清楚焦点样式；焦点顺序遵从文档结构：导航 → 顶栏 → 主舞台 → 底部状态栏。Tab/Shift+Tab 顺序浏览，Enter 激活，Space 切换按钮/复选项，Escape 关搜索面板、Agent 抽屉或弹窗并把焦点退回打开它的按钮。搜索支持 Ctrl/Cmd+K 进入、Escape 清空或退出；首期可只筛选真实本地游戏与打开真实视图的命令。焦点不得落在关闭抽屉的隐藏内容上；打开 modal 审批后焦点留在弹窗内，关闭后回到触发点。

hover/focus 可轻微上浮；按压到 `scale(0.97)`，导航指示条在 180–300ms 内用弹簧曲线移动。避免悬浮后才显示的关键信息；触控无需悬浮也能操作。网页 `prefers-reduced-motion: reduce` 与用户 `[data-motion="reduced"]` 开关都会清除过渡和位移动画；省电 `[data-power="save"]` 同样降低动效、模糊和装饰阴影，静态状态仍有明确文字反馈。隐私 `[data-privacy="on"]` 降低背景干扰与模糊；专注模式不能删除操作确认和状态信息。

## Token 与约定选择器

文件 `src/styles/tokens.css` 定义 CSS 通道 token 与主题；新外壳容器设 `[data-gga]`，用 `data-theme="ocean|mist|light|sakura"`、`data-accent="sky|lilac|sakura"`、`data-motion="reduced"`、`data-power="save"`、`data-privacy="on"` 驱动变量。`--glass-blur` 默认 20px；`--motion-fast`、`--motion-panel`、`--motion-nav` 分别为 180、240、300ms。`prefers-reduced-motion` 不依赖 JS 即生效。

Tailwind config 的 `important: '[data-gga]'` 只给工具类加根作用域；所有工具类放在 `[data-gga]` 的后代，**不放容器本身**。这样保护旧版 `.container` 和既有样式；preflight、`container` 核心类均关闭。颜色 `canvas/panel/raised/ink/muted/line/highlight/scrim/accent/on-accent/focus`、状态 `idle/working/needs_you/blocked/done`、字体 `font-ui/font-code`、语义字号 `text-title/text-heading/text-body/text-meta`、布局宽度 `rail/agent/topbar`、玻璃 `bg-glass/backdrop-blur-glass`、封面 `shadow-cover`、弹性 `duration-nav/ease-spring/scale-press` 映射到 CSS 变量。

## 共享组件交付边界

- `AmbientBackground` 只消费外观偏好和当前取色。缓动只改变装饰层，不对内容整体设置透明度。`AppShell` 负责导航胶囊、窗口布局、抽屉与键盘焦点，业务请求由调用者提供。
- `GameCoverCard` 在 `[data-cover]` 上设置 `--cover-color`（空格分隔的 RGB 通道），使用 `shadow-cover`；悬停轻提并微放大，失焦恢复。按钮和文字有独立衬底。线性 SVG 不用系统表情，图片无障碍替代文字不能泄露隐私模式下的标题。
- `TaskStatusBadge` 只接收展示五态和可读短句。`ToolCallLine` 默认折叠，只接收已脱敏的摘要及细节，禁止透传原始 SSE 或进程参数。`SecretField` 不持久化输入，显隐与复制是两个动作，失焦重新掩码。
- `SafetyConfirmModal` 区分清理与卸载；`FourStepWriteTracker` 不推测执行结果。`FriendlyEmptyState` 提供具体下一步，加载骨架不替代错误信息。控件无论开关均保持明确状态，减少动效不等于减少反馈。
- 侧栏、顶栏、游戏卡、抽屉/弹窗分别采用 20、16、16、24px 模糊，文字用独立衬底。菜单或弹窗打开和关闭均有 180–300ms 反馈；无超过 400ms 的交互过渡。长路径、标签及日文标题可换行或键盘展开。进度与容量数字使用 `tabular-nums`，仅在折叠的路径、哈希与命令中使用等宽字体。
- `TODO`：按需开启开发预览。M3 三条路线分别呈现「找现成中文 / 完整翻译 / 游戏内实时翻译」，LunaTranslator、XUnity、Ollama 的连接必须由检测结果支撑；术语对照仅在审校上下文启用 A/R 接受或拒绝，文本编辑时不拦截。这些预览不得触发真实写操作。

### 反模式

禁止把本地规则匹配说成模型对话；把 M4、在线汉化搜索、Luna 启动、网盘下载中未配置的能力伪装为已接入；以数字 KPI 卡片代替游戏选择；只用颜色传递任务状态；让用户把隔离区误认系统回收站；卸载时忽略/覆盖存档或省略二次确认；把密码或 token 放到 URL、日志或长期事件详情；让壁纸或玻璃降低读字对比；使用不停的背景视频、粒子、呼吸灯或自动轮播；通过随内容主色变化的正文色牺牲对比；关闭减少动态效果时去掉操作反馈。

## 界面预览

图片使用合成游戏目录和压缩包。下列 Agent 界面来自 macOS 上的无头 Chromium 与真实侧车联调，独立窗口为浏览器弹窗。

![Agent 首页](../docs/ui/agent-home.jpg)

[入库计划](../docs/ui/agent-plan.jpg) · [入库与体检回执](../docs/ui/agent-receipt.jpg) · [独立对话窗口](../docs/ui/window-chat.jpg) · [侧栏设置](../docs/ui/nav-settings.jpg) · [430px 窄屏](../docs/ui/agent-mobile.jpg) · [逐卷哈希校验](../docs/ui/volume-hash-check.jpg) · [任务历史、取消与重试](../docs/ui/task-history.jpg) · [隔离区](../docs/ui/quarantine.jpg) · [切换工作区](../docs/ui/workspace-switch.jpg) · [游戏资料编辑](../docs/ui/game-meta-edit.jpg) · [启动计划](../docs/ui/launch-plan.jpg) · [启动结果](../docs/ui/launch-result.jpg) · [VNDB 匹配](../docs/ui/vndb-match.jpg) · [补丁兼容检查](../docs/ui/patch-check.jpg) · [翻译原文来源](../docs/ui/translate-sources.jpg) · [翻译测试](../docs/ui/translate-test.jpg) · [后端配置](../docs/ui/translate-backends.jpg) · [OpenList 浏览下载](../docs/ui/openlist-browser.jpg) · [OpenList 未配置](../docs/ui/openlist-unconfigured.jpg) · [连接码说明](../docs/ui/connect-unauthorized.jpg) · [断线自助与自动重连](../docs/ui/connect-unreachable.jpg) · [Agent 内核状态与切换](../docs/ui/agent-kernel-status.jpg) · [未接模型引导](../docs/ui/agent-kernel-guide.jpg) · [思考与工具调用](../docs/ui/agent-thought-tools.jpg)

### 首版工作台

以下编号截图保留首版导航和助手布局，供对照。

![游戏库](../docs/ui/01-library.jpg)

![清理确认](../docs/ui/04-cleanup-confirm.jpg)

| 文件 | 内容 |
| --- | --- |
| `01-library.jpg` | 游戏库海报视图：扫描后入库，缺封面时用标题生成的占位图。 |
| `02-game-details.jpg` | 游戏详情抽屉：本机状态、占用、目录、存档位置；检测引擎、启动前体检、管理存储三个动作。 |
| `03-extract-plan.jpg` | 解压页：预检计划（格式、后端、目标、条目清单）与下方密码库。 |
| `04-cleanup-confirm.jpg` | 清理确认弹窗：列出范围，勾选核对后才能执行。 |
| `05-appearance.jpg` | 设置页的外观与偏好。 |
| `06-theme-light.jpg` | 晴空白主题下的游戏库。 |
| `07-privacy-list.jpg` | 列表视图 + 隐私模式：封面、标题、工作区名都隐藏。 |
| `08-tasks-drawer.jpg` | 任务抽屉：筛选、状态徽标、受控的任务详情。 |
| `09-command-search.jpg` | Ctrl/Cmd+K：本地游戏与页面跳转。 |
| `11-narrow-430.jpg` | 430px 宽：底部导航、两列卡片。 |
| `12-tauri-macos-window.jpg` | macOS 上 `cargo build --features custom-protocol` 出的调试包，侧车由应用拉起。 |
| `13-prelaunch.jpg` | 详情抽屉里的启动前体检：只读结论，硬伤排在警告前，每条给「怎么办」。 |
