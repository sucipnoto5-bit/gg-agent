# 0003: M1 网盘下载引擎选型（pan-engine 外部进程路线）

- 状态：accepted（Owner 拍板，依据 issue #3 Muse 核实报告）
- 日期：2026-12-20
- 背景：issue #3（Muse）核实了 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader)
  的 `pan/` 目录（pan-engine）：Go 写的独立网盘下载后台进程，stdin/stdout JSON 协议
  （protocol.json 52 方法+事件流），Provider 覆盖百度/夸克/123/Mega/PikPak/直链/Telegram/磁力，
  含扫码登录（startQR/pollQR）、DPAPI 加密账号、验证码挂起（pendingCaptchas）、
  多连接下载/续传/校验/队列/进度事件流。与 M1 需求几乎同构，可能整条换掉 Playwright 路线。
  全仓 GPL-3.0，用法需先拍板。

## 决策一：用法选 pan-engine 路线（Muse 推荐的外部进程形态）

**结论：采纳 Muse 推荐——pan-engine 作为外部进程，GG-Agent 只经 JSON 协议通信。**

- GG-Agent 不链接、不打包 pan-engine 代码，只通过 stdin/stdout JSON 协议（protocol.json）对话
- 分发形态：**用户自装或首次运行引导从原项目下载**（随包分发二进制会触发 GPL 源码义务，
  引导下载+附许可证说明是最干净的形态；是否内置便携版待 spike 后结合 Day 10 分发策略定）
- **锁版本**：适配层固定 pan-engine 版本，把协议变化挡在 M1 内部（单人维护+AI 生成+迭代快，接口可能变）
- **适配层职责**：pan-engine 的数据目录/任务格式 → GG-Agent 的 op_log/四区目录对账；
  下载完成事件 → M2 解压入口；进度事件 → CLI/GUI 进度推送
- **Day 6-7 改道**：从"自写 Playwright driver + aria2"改为"pan-engine 适配层 + 直链保底 + 监控目录降级"，
  省下的时间还给 M2 和 GUI 轨道，细节不降

### 许可证边界（与 ADR-0002 决策二同构）

- pan-engine 是 GPL-3.0 → 外部进程调用（进程隔离+标准协议），不链接不注入，GPL 边界最说得清
- **不打包分发其代码**；引导下载形态附原项目许可证说明
- "紧密通信是否构成衍生"的灰色地带：**Owner 知情拍板接受此形态**（与 LunaTranslator 外部进程决策一致）；
  保险起见联系作者问授权意向（决策二）
- 主体许可证保持 MIT（ADR 0002 决策六已定），不为单模块改 GPL

## 决策二：联系作者打招呼

**结论：要联系。** 在 GitHub 原仓库开 issue 或 Discussions，礼貌说明用途（开源工具 GG-Agent
经标准协议调用 pan-engine 作为可选网盘引擎，不打包不分发其代码，引导用户自装），
问独立分发或授权的意向。这是合规保险，不是阻塞项——作者不回复也不影响 spike 与适配层设计
（外部进程形态本身已合规）。

## 决策三：MVP 网盘覆盖范围

**结论：MVP 认夸克+百度（galgame 资源大头），123/Mega 可选支持，UC/115/迅雷/飞猫后置。**

- pan-engine 现成 Provider：百度/夸克/123/Mega/PikPak/直链/Telegram/磁力——覆盖 galgame 资源大头
- pan-engine 没有的：UC/115/迅雷/飞猫 → **后置到 MVP 之后**（阶段4+ 评估：自写 driver 或等上游支持或接 OpenList）→ **2026-12-21 已定接入方案：OpenList 本地桥接（81 驱动全覆盖，含迅雷/UC/115/飞猫），详见 docs/channel-roadmap.md**
- 降级链：pan-engine（主路）→ 直链 aria2（保底1）→ 监控目录（保底2）——三路至少一路通，Day 8 输入不断档

## 风险与 spike（写入 dev-schedule 周1）

Muse 风险清单全部采纳：
1. 接口可能变 → 锁版本+适配层隔离（决策一）
2. 网盘 API 非官方，平台改版/风控升级会坏 → 所有路线共同风险；用它的好处是上游有人修
3. 账号风控/验证码真实存在 → 产品文案明说：只登自己的账号、下自己有权利的文件、速度取决于自己的会员
4. Muse 未运行过它、未审凭证存储 → **spike 专门看 DPAPI 用法和日志脱敏，确认凭证不出本机**
5. 数据目录/任务格式对账 → 适配层负责（决策一）

### spike-5（新增，周1，半天到一天）

用自己账号的夸克和百度分享各一条，验证：
- [ ] detect 吃整段分享文案（provider/分享id/提取码识别正确）
- [ ] 扫码登录（startQR/pollQR）+ DPAPI 保存账号（**凭证不出本机**）
- [ ] 勾选文件下载到指定目录
- [ ] 断点续传
- [ ] 登录失效和验证码的错误形态（pendingCaptchas 挂起流程）
- [ ] 进度事件流驱动 GG-Agent CLI
- [ ] **日志脱敏审计**：确认凭证/token 不进日志（对齐红线7 op_log 卫生）
- 过了 → Day 6-7 改道 pan-engine 适配层；不过 → 回退 Playwright spike + 监控目录保底（原路线）

## 后果

- 正面：Day 6-7 从自写五个 driver 变成接一个进程+适配层；网盘 API 脏活（风控/验证码/转存重试）上游有人修；省下的时间还给 M2/GUI
- 负面：依赖单人维护项目（锁版本缓解）；GPL 边界靠进程隔离+引导下载形态（Owner 已知情拍板）；UC/115/迅雷/飞猫 MVP 不支持
- 遗留：联系作者问授权意向（决策二，非阻塞）；OpenList 长期方案仍记录在案（ADR-0002）

## 决策归属表（issue #3 三问全部落定）

| # | 问题 | 结论 |
|---|---|---|
| 1 | 用法选哪条 | 外部进程 JSON 协议（Muse 推荐路线1），锁版本+适配层 |
| 2 | 联系作者？ | 要（合规保险非阻塞，GitHub issue/Discussions 问授权意向） |
| 3 | MVP 网盘范围 | 夸克+百度为主，123/Mega 可选，UC/115/迅雷/飞猫后置 |