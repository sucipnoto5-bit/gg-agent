# 第三方项目许可证核对（issue #117）

核对时间：2026-12-24。方式：GitHub license API + 逐个读取 LICENSE 原文。
范围：issue #114 提到的 Agent 框架与界面项目，以及 DeepSeek Harness（DSH）。

## 结论表

| 项目 | 仓库 | 许可证（实测） | 与 GGA 的关系 | 使用边界 |
| --- | --- | --- | --- | --- |
| DeepSeek Harness（DSH） | deepseek-ai/deepseek-harness | MIT（LICENSE 原文确认） | 作为**外部 ACP 内核进程**接入（`dsh --profile acp`） | 可参考/可复制（保留版权与许可文本）；当前未复制任何代码 |
| Hermes Agent | NousResearch/hermes-agent | MIT（LICENSE 原文为 MIT；GitHub API 识别为 NOASSERTION 是版权行格式问题） | 可经 ACP 外部进程接入（若其提供 ACP 适配） | 同上，未复制代码 |
| hermes-webui | nesquena/hermes-webui | MIT | 界面布局思路参考 | 未复制代码；复制需保留版权声明 |
| AionUi | iOfficeAI/AionUi | Apache-2.0 | 多 Agent 接入思路参考 | 复制需保留版权/NOTICE 与专利条款；未复制 |
| Hermes-CN-Desktop | Eynzof/Hermes-CN-Desktop | **PolyForm Noncommercial 1.0.0**（商用需另行授权） | **只可看公开描述了解产品形态** | **不能复制代码、不能并入 MIT 仓库**（含界面/配置/脚本片段）；需要同等能力就独立实现 |
| DeepSeek Windows App | DeepSeek-Windows-App（组织说明页） | 无 LICENSE 文件、无源码；README 自称 MIT | 产品形态参考（插件管理/定时/后台任务/本地预览） | 不作为代码来源；仅参考「有这些功能」 |

## 规则

1. 本仓库（MIT）**不直接复制**上表任何项目的代码；Agent 内核一律走
   ACP 外部进程调用（`codex-acp` / `claude-agent-acp` / `gemini --acp` /
   `dsh --profile acp`），保持「GPL/非商用组件只做外部进程调用」的原则。
2. 若将来确实需要复制 MIT / Apache-2.0 项目的代码片段：在提交里注明
   来源仓库与 commit，保留原版权与许可文本，并在本文件追加条目；
   Apache-2.0 需同时保留 NOTICE 内容。
3. PolyForm Noncommercial（Hermes-CN-Desktop）**禁止任何代码级复用**；
   其界面/交互只能作为「别人这样做过」的事实参考，由本项目独立实现。
4. DSH 的 MCP 客户端配置、ACP 服务端接口等协议级事实属于接口文档，
   按其公开文档使用，不复制其实现代码。

## 备注

- DSH 仓库自带 `THIRD_PARTY_NOTICES.md` 披露其依赖许可；若通过 npm
  安装 `@deepseek-ai/dsh`，其依赖许可见该文件，不并入本仓库。
- 本文件对应 issue #117；接入方案见 [docs/agent-integration.md](agent-integration.md)。
