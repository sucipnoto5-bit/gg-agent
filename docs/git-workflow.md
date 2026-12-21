# Git 工作流与发版规范

> 适用范围：GG-Agent 全部仓库（主体 repo + 未来的模块插件 repo）
> 原则： trunk-based 简化版（小团队/个人项目不搞 Git Flow 重量级流程），但 tag 和 release 纪律严格。

## 1. 分支模型

```
main          ← 唯一长期分支，始终可发版；每次合并即一次可交付状态
  ├── feat/m2-extractor-scheduler    ← 功能分支（feat/模块-简述）
  ├── fix/m1-quark-adapter-crash     ← 修复分支（fix/问题-简述）
  ├── docs/readme-zh                ← 文档分支（docs/主题）
  └── chore/ci-github-actions        ← 杂务分支（chore/主题）
```

规则：
- **禁止直接 push main**（开源后启用分支保护；现在个人阶段自律）
- 功能分支生命周期 ≤ 3 天，超期拆小
- 分支命名：`<type>/<scope>-<slug>`，type ∈ {feat, fix, docs, chore, refactor, test, perf}
- 合并方式：**squash merge**（main 上保持每个功能一个干净 commit）

## 2. Commit 规范（Conventional Commits）

```
<type>(<scope>): <中文或英文简述，≤72字符>

[可选正文：为什么改、改了什么、影响面]

[可选 footer：BREAKING CHANGE / Closes #123 / Ref: ADR-0001]
```

type 取值：
| type | 用途 |
|---|---|
| feat | 新功能（对应模块 M1~M5 或 core/agent） |
| fix | 缺陷修复 |
| docs | 仅文档 |
| style | 格式（不动逻辑） |
| refactor | 重构（不修缺陷不加功能） |
| perf | 性能优化 |
| test | 测试增改 |
| chore | 构建/依赖/CI/杂务 |
| revert | 回滚 |

scope 示例：`m2-extractor` `m3-translator` `core-safety` `agent` `gui` `ci` `docs`

**安全红线 commit 特别标记**：凡涉及 core/safety.py、删除路径、写回路径的改动，
commit message 必须带 `SAFETY` 标记并在 PR 描述中列出红线测试证据：

```
fix(core-safety): 回滚校验在Windows长路径下失效 SAFETY

- 根因：os.path.realpath 在 >260 字符路径返回截断值
- 修复：改用 \\?\ 前缀扩展路径
- SAFETY 证据：tests/test_safety_rollback.py 新增 3 个长路径用例，全绿
```

## 3. 版本与 Tag（SemVer）

`v主.次.补`（语义化版本，发版即打 tag，tag 即发版）：

| 位 | 递增条件 | 示例 |
|---|---|---|
| 主 | 破坏性架构变更/不兼容升级 | v1.0.0 → v2.0.0 |
| 次 | 新功能模块（M2→M3 落地） | v0.1.0 → v0.2.0 |
| 补 | 缺陷修复/小改进 | v0.1.0 → v0.1.1 |

阶段约定：
- **v0.x**：MVP 期，API/数据结构可能变，CHANGELOG 里标注"不兼容变更"
- **v1.0.0**：MVP 全流程（下载→解压→翻译→部署→清理）实测可用后
- **v1.x**：功能迭代；每模块独立成熟后可拆子版本（gg-agent-m2-v1.2.0）

Tag 操作：
```bash
git tag -a v0.1.0 -m "MVP 首个可用版：M1~M5 全链路"
git push origin v0.1.0   # 触发 CI 发版流水线（见 §5）
```

**禁止**：无 tag 发版、tag 后改写历史（tag 不可变原则）。

## 4. PR（Pull Request）与合并规范

### 何时开 PR
- 功能分支完成一个可验证交付物（对应 dev-schedule.md 的每日交付）
- 任何 SAFETY 标记改动（强制 PR + 双人/自审 checklist）

### PR 描述模板（.github/pull_request_template.md）
```markdown
## 变更内容
<一句话说清改了什么>

## 动机
<为什么改；关联 issue/ADR>

## 测试证据
- [ ] 新增/修改测试通过（pytest 输出粘贴）
- [ ] 真实样本验证（哪个样本、什么结果）
- [ ] SAFETY 红线：涉及删除/写回/凭证的改动附回滚测试证据

## 影响面
<涉及模块/是否破坏兼容/是否需要迁移>

## Checklist
- [ ] commit 符合 Conventional Commits
- [ ] 文档已同步（docs/ 或模块 README）
- [ ] CHANGELOG 条目已写（用户可感知的变更）
```

### 审核规范
| 改动类型 | 审核要求 |
|---|---|
| 普通 feat/fix | 自审（作者过一遍 checklist）即可合并 |
| SAFETY 标记改动 | **强制自审 + 红线测试全绿**，CI 的 safety 扫描通过 |
| 依赖新增 | 检查许可证（GPL 组件只能外部进程调用，见 reference-projects.md 合规表） |
| 破坏性变更 | PR 标题带 `[BREAKING]`，CHANGELOG 显著标注，次版本号+1 |
| 文档 | 免审直接合并 |

开源后追加：外部贡献者 PR 需 1 名 maintainer 审核通过才合并（维护者拥有最终决定权）。

### 合并规范
- squash merge 到 main
- 合并前 CI 必须全绿（lint + test + safety-scan + build）
- 合并后删除功能分支
- main 始终可发版（合并即交付）

## 5. CI/CD 工作流（GitHub Actions）

### 流水线定义（.github/workflows/）

```yaml
# ci.yml — 每次 push/PR 触发
name: CI
on: [push, pull_request]
jobs:
  lint-test:
    # ruff (lint) + pytest (测试) + coverage 上报
  safety-scan:
    # 自定义扫描：grep 代码中禁止 os.remove/shutil.rmtree 直用（必须走 core.safety）
    # 凭证文件检测：确保 *.enc/.env/credentials/ 不被提交
  build:
    # tauri build + pyinstaller 侧车打包（产物上传为 artifact）
```

```yaml
# release.yml — tag v* 推送触发
name: Release
on:
  push:
    tags: ['v*']
jobs:
  build-release:
    # Windows: tauri build → MSI + Python 侧车 onedir → zip
  publish:
    # GitHub Release：自动附 CHANGELOG 对应版本段落 + 安装包 + SHA256SUMS
```

### safety-scan 规则（红线进 CI，不靠自觉）
CI 里跑自定义脚本扫描全代码库：
1. `os.remove` / `shutil.rmtree` / `Path.unlink` 直接调用 → **失败**（必须用 core.safety 的回收站封装）
2. `send2trash` 之外的删除实现 → 警告
3. 硬编码密码/token/凭证字符串 → 失败
4. .gitignore 覆盖物被 track（*.db/*.enc/credentials/）→ 失败
5. core/safety.py 被修改 → 强制要求 tests/test_safety_* 全绿（变更检测触发）

**设计意图**：软删除红线不是文档承诺，是 CI 强制。任何人（包括未来的我/外部贡献者）
写了真删代码，PR 直接红，合不进去。

## 6. CHANGELOG 规范

`CHANGELOG.md` 放仓库根目录，Keep a Changelog 格式 + 中文：

```markdown
# Changelog

## [v0.1.0] - 2026-12-31
### 新增
- M2 解压调度器：魔数识别+嵌套解压+密码库匹配
- MCP server：外部 AI Agent 可操作 GG-Agent
### 安全
- 软删除红线 CI 强制扫描上线
### 修复
- ...
```

规则：
- 每次发版（tag）必须有对应 CHANGELOG 段落
- 用户可感知变更必写（新功能/行为变化/已知问题）
- SAFETY 相关变更在"安全"小节显著标注

## 7. 仓库治理（开源后）

### 仓库结构（未来拆分为多 repo 时）
```
gg-agent            ← 主 repo（Tauri shell + Python 后端 + 文档）
gg-agent-skills     ← Agent skills 包（MCP 工具定义，可独立版本）
gg-agent-pwd-dict   ← 社区密码字典（众包，独立 repo+许可证）
```

### 治理角色
| 角色 | 职责 | 权限 |
|---|---|---|
| Owner（你） | 方向决策/发版/最终仲裁 | 全部 |
| Maintainer | 模块负责人/PR 审核/issue 分诊 | merge 权 |
| Contributor | 外部贡献者 | PR 提交权 |

### 社区准入（开源后启用）
- Issue 模板：bug 报告（复现步骤+环境）/ 功能建议 / 样本求助（解压失败的游戏包，注意版权：只收元数据不收本体）
- PR 准入：CI 全绿 + 审核通过 + 许可证合规（新增依赖过合规表）
- 行为准则：Contributor Covenant（标准模板）
- 安全漏洞：私下披露通道（SECURITY.md 的 GitHub 私下漏洞报告，不公开 issue 细节）

### 版本支持策略
- 只维护最新 minor（v0.2.x 发版后，v0.1.x 停止修复，安全红线类 bug 例外回移至 latest 3 个 minor）
- 安全红线（真删/凭证泄漏）bug：任何在维版本立即 hotfix

### ⚠ 待 Owner 操作：分支保护 ruleset（agent 无法完成）

**现状**：main 分支**无保护**——CI 红了代码照样能合、能直推/force push/删 main。
agent 已尝试用 fine-grained token 通过 `gh api repos/.../rulesets` 创建 ruleset，
**持续 422 失败**（token 权限或 API 格式限制，试了 4 种参数组合均被拒）。
**此操作必须由 Owner 在 GitHub 网页手动完成**，agent 做不到，记住这条。

**Owner 操作步骤**（仓库 → Settings → Rules → Rulesets → New branch ruleset）：
- Target: `main`（或 `~DEFAULT_BRANCH`）
- Enforcement: **Active**
- Rules（建议全开）：
  - ✅ **Require a pull request before merging**：required approvals = **0**
    （⚠ 必须设 0：多 agent 共用同一身份，GitHub 不允许作者 approve 自己的 PR，
     设 1 或强制 Code Owners 审核会**死锁**——这条写进 CONTRIBUTING 内部协作节，
     免得某个 agent"帮忙加固"反而锁死流程）
  - ✅ Require lines of code to be signed? 否（个人项目不强制）
  - ✅ **Require linear history**（禁 merge commit，保持 squash 纪律）
  - ✅ **Block force pushes**
  - ✅ **Restrict deletions**（禁删 main）
  - ✅ Require status checks to pass：勾选 **CI 的三个 job**
    （Lint + Test / Safety Red-line Scan / Build check）——CI 红即不可合并

**配套（ruleset 开后再做）**：
1. agent 凭证降级：生成 fine-grained token，**只给 Contents:read/write + Pull requests:read/write**，
   **不给 Administration/Workflows**（改不了 CI 配置与 ruleset，裁判才成立）
2. CI workflow 改造：safety-scan 改从 **main 分支取脚本**（`actions/checkout` 指定 `ref: main` +
   只取 `scripts/safety_scan.py`），而不是跑 PR 分支里的脚本——否则 PR 能把扫描器自己改绿，
   红线形同虚设（issue #1 Muse 指出，待 ruleset 开后修 `.github/workflows/ci.yml`）
3. 可选：CODEOWNERS 文件（但共用身份下别启用 required review，见上）

**在 ruleset 生效前的临时纪律**（agent 自律，写进 CONTRIBUTING）：
- 不走 direct push main，一律开 PR（即使 approvals=0 也让 CI 跑一遍）
- 不改 `.github/workflows/` 与 `scripts/safety_scan.py` 的扫描逻辑除非 issue 明确要求
- 不 force push、不删分支、不改历史